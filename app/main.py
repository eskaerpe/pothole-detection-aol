import asyncio
import errno
import logging
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import Lock
from datetime import date, datetime, timezone
from typing import Literal

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from app.auth import AuthConfig, AuthManager
from app.attempt_publication import BundleReader, PublicationError
from app.batch_store import BatchConflict, BatchStore
from app.contracts import NO_REVIEW_TOKEN
from app.priority_routes import build_priority_router
from app.priority_store import PriorityStore
from app.private_upload import UploadRejected
from app.storage_quota import QuotaUnavailable, StorageRuntime
from app.upload_capacity import UploadCapacityExceeded
from app.upload_reconciliation import verify_ppm_bytes
from app.video_processing import VideoLimits, max_ppm_evidence_bytes
from app.worker import BatchWorker, ProcessingConfig

DEFAULT_MAX_EVIDENCE_BYTES = max_ppm_evidence_bytes(1920, 1080)


class RejectPayload(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class ReviewPayload(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=128)
    disposition: Literal['confirmed', 'no_confirmed_finding', 'needs_further_inspection']
    note: str | None = Field(default=None, max_length=2000)
    detection_judgments: dict[str, Literal['confirmed', 'false_positive']] | None = None
    expected_review_id: str = Field(min_length=1, max_length=128)

    @field_validator('expected_review_id')
    @classmethod
    def _validate_expected_review_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('expected_review_id must not be blank')
        return value

    @model_validator(mode='after')
    def _validate_disposition_judgments(self):
        if self.disposition == 'no_confirmed_finding' and self.detection_judgments:
            if any(verdict == 'confirmed' for verdict in self.detection_judgments.values()):
                raise ValueError('no_confirmed_finding cannot include confirmed detection judgments')
        return self


class _DemoSimulatedDetector:
    """Explicit opt-in empty fixture detector for local demo mode only (never real AI)."""

    simulated = True

    def detect(self, image):
        return []


class _UploadSlots:
    def __init__(self, maximum):
        if type(maximum) is not int or maximum <= 0:
            raise ValueError('positive active upload limit required')
        self.maximum = maximum
        self.active = 0
        self.lock = Lock()

    @contextmanager
    def reserve(self):
        with self.lock:
            if self.active >= self.maximum:
                raise UploadCapacityExceeded('upload capacity exhausted')
            self.active += 1
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1


async def _run_upload_worker(func, *args):
    task = asyncio.create_task(run_in_threadpool(func, *args))
    cancelled = False
    # Keep the reservation and descriptors alive even under repeated cancellation.
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except BaseException:
                break
    if cancelled:
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    if not task.cancelled():
        task.exception()
    await anyio.lowlevel.checkpoint_if_cancelled()
    return task.result()


def _check_free_space(root, required):
    # This snapshot is best effort; other writers can consume space immediately.
    try:
        info = os.fstatvfs(root)
    except OSError as exc:
        raise UploadCapacityExceeded('upload capacity unavailable') from exc
    if info.f_bavail * info.f_frsize < required:
        raise UploadCapacityExceeded('upload capacity exhausted')


class _CheckedStream:
    def __init__(self, source, root):
        self.source, self.root = source, root

    def read(self, size):
        chunk = self.source.read(size)
        _check_free_space(self.root, len(chunk))
        return chunk


def create_app(database_path, storage_path, auth_config, *, max_upload_bytes=30_000_000,
               max_active_uploads=2, max_storage_bytes=1_000_000_000,
               max_storage_entries=100_000, max_evidence_bytes=DEFAULT_MAX_EVIDENCE_BYTES,
               detector_adapter=None, processing_config: ProcessingConfig | None = None,
               worker_shutdown_timeout: float = 10.0, detector_mode: str | None = None):
    # One process and one application runtime must own all writers to this root.
    if detector_adapter is not None and processing_config is None:
        raise ValueError('explicit processing_config required with detector_adapter')
    if type(worker_shutdown_timeout) not in (int, float) or worker_shutdown_timeout <= 0:
        raise ValueError('positive worker_shutdown_timeout required')
    resolved_mode = detector_mode or (
        'unconfigured' if detector_adapter is None
        else ('simulated_fixture' if getattr(detector_adapter, 'simulated', False) else 'configured')
    )
    Path(storage_path).mkdir(mode=0o700, parents=True, exist_ok=True)
    capacity = _UploadSlots(max_active_uploads)
    if (type(max_upload_bytes) is not int or max_upload_bytes <= 0
            or type(max_storage_bytes) is not int or 2 * max_upload_bytes > max_storage_bytes):
        raise ValueError('invalid upload capacity configuration')

    @asynccontextmanager
    async def lifespan(app):
        runtime = StorageRuntime(
            storage_path, max_storage_bytes=max_storage_bytes,
            max_entries=max_storage_entries, max_upload_bytes=max_upload_bytes,
            max_evidence_bytes=max_evidence_bytes,
        )
        app.state.storage_runtime = runtime
        app.state.worker_shutdown_timed_out = False
        app.state.detector_mode = resolved_mode
        worker = None
        try:
            if detector_adapter is not None:
                worker = BatchWorker(reports, runtime, detector_adapter, processing_config)
                worker.start_background()
            app.state.batch_worker = worker
            try:
                priority.refresh()
            except Exception:  # dashboard prioritas tidak boleh menghalangi aplikasi menyala
                logging.getLogger(__name__).exception('sinkronisasi dashboard prioritas gagal saat start')
            yield
        finally:
            if worker is None:
                runtime.close()
            else:
                stopped = worker.stop(timeout=worker_shutdown_timeout)
                if stopped:
                    runtime.close()
                else:
                    app.state.worker_shutdown_timed_out = True
                    worker.set_on_stopped(runtime.close)

    app = FastAPI(title='Pothole Inspection Foundation', lifespan=lifespan)

    @app.middleware('http')
    async def private_admin_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/admin') or request.url.path.startswith('/auth'):
            response.headers.setdefault('Cache-Control', 'private, no-store')
            response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        return response

    reports = BatchStore(database_path)
    reports.initialize()
    priority = PriorityStore(database_path)
    priority.initialize()
    auth = AuthManager(database_path, auth_config)
    auth.initialize()
    app.include_router(auth.router)

    ui_root = Path(__file__).resolve().parent
    templates = Jinja2Templates(directory=str(ui_root / 'templates'))
    app.mount('/static', StaticFiles(directory=str(ui_root / 'static')), name='static')
    app.include_router(build_priority_router(priority, auth, templates))

    @app.get('/', response_class=HTMLResponse)
    def public_page(request: Request):
        return templates.TemplateResponse(request, 'public.html', {})

    @app.get('/admin', response_class=HTMLResponse)
    def admin_page(request: Request):
        return templates.TemplateResponse(
            request,
            'admin.html',
            {
                'authenticated': auth.has_valid_session(request),
                'detector_mode': resolved_mode,
            },
        )

    @app.get('/health')
    def health():
        return {'status': 'ok', 'ai_ready': False}

    @app.post('/reports', status_code=201)
    async def upload(request: Request):
        road = request.headers.get('X-Road-Location', '').strip()
        observed = request.headers.get('X-Observed-Date', '')
        try:
            parsed_date = date.fromisoformat(observed)
            if parsed_date.isoformat() != observed:
                raise ValueError
        except ValueError:
            raise HTTPException(422, 'Invalid observed date') from None
        if not road or len(road) > 300 or request.headers.get('X-Consent') != 'true':
            raise HTTPException(422, 'Road location and consent required')
        if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'video/mp4':
            raise HTTPException(415, 'Expected video/mp4')
        length = request.headers.get('content-length')
        if length is not None:
            if not length.isdecimal():
                raise HTTPException(400, 'Invalid content length')
            if int(length) > max_upload_bytes:
                raise HTTPException(413, 'Upload too large')
        try:
            with capacity.reserve():
                runtime = app.state.storage_runtime
                with runtime.quota.reserve(2 * max_upload_bytes) as root:
                    _check_free_space(root, 2 * max_upload_bytes)
                    return await process_upload(request, road, observed, runtime.upload, root)
        except (UploadCapacityExceeded, QuotaUnavailable):
            raise HTTPException(503, 'Upload capacity unavailable') from None
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM, errno.EROFS):
                raise HTTPException(503, 'Upload storage unavailable') from None
            raise
        except sqlite3.OperationalError as exc:
            code = getattr(exc, 'sqlite_errorcode', None)
            if isinstance(code, int) and (code & 255) in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY,
                                                          sqlite3.SQLITE_PERM, sqlite3.SQLITE_CANTOPEN):
                raise HTTPException(503, 'Upload storage unavailable') from None
            raise

    async def process_upload(request, road, observed, storage, root):
        report_id = secrets.token_hex(16)
        received = datetime.now(timezone.utc).isoformat()
        size = 0
        name = '.incoming-' + secrets.token_hex(32)
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root)
        try:
            with os.fdopen(fd, 'w+b') as temporary:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_upload_bytes:
                        raise HTTPException(413, 'Upload too large')
                    if chunk:
                        _check_free_space(root, len(chunk))
                        temporary.write(chunk)
                temporary.seek(0)

                def persist(ref):
                    with reports.connect() as db:
                        db.execute('INSERT INTO reports (id, road_location, observed_date, received_at, video_storage_key, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                                   (report_id, road, observed, received, ref, size, received))
                        db.execute('INSERT INTO report_consents (report_id, consent) VALUES (?, 1)', (report_id,))

                # A crash between file publication and DB commit can leave an orphan file.
                # Keep it for manual reconciliation; startup never deletes unknown files.
                try:
                    await _run_upload_worker(storage.save_reserved, root, _CheckedStream(temporary, root), persist)
                except UploadRejected as exc:
                    raise HTTPException(422, str(exc)) from None
        finally:
            os.unlink(name, dir_fd=root)
        return {'id': report_id}

    @app.post('/admin/reports/{report_id}/select')
    def select_report(report_id: str, _=Depends(auth.require_csrf)):
        try:
            reports.select(report_id)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            if reports.get_report(report_id) is None:
                raise HTTPException(404, 'Report not found') from None
            raise HTTPException(409, 'Report is not pending') from None
        return {'id': report_id, 'selection': 'selected'}

    @app.post('/admin/reports/{report_id}/deselect')
    def deselect_report(report_id: str, _=Depends(auth.require_csrf)):
        try:
            reports.deselect(report_id)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            if reports.get_report(report_id) is None:
                raise HTTPException(404, 'Report not found') from None
            raise HTTPException(409, 'Report is not selected') from None
        return {'id': report_id, 'selection': 'pending'}

    @app.post('/admin/reports/{report_id}/reject')
    def reject_report(report_id: str, payload: RejectPayload, _=Depends(auth.require_csrf)):
        try:
            reports.reject(report_id, payload.reason)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            if reports.get_report(report_id) is None:
                raise HTTPException(404, 'Report not found') from None
            msg = str(exc)
            if 'reason' in msg:
                raise HTTPException(422, msg) from None
            raise HTTPException(409, msg) from None
        return {'id': report_id, 'selection': 'rejected', 'rejection_reason': payload.reason.strip()}

    @app.get('/admin/reports')
    def inbox(_=Depends(auth.require_session)):
        return reports.list_reports()

    @app.get('/admin/reports/{report_id}/media')
    def media(report_id: str, request: Request, _=Depends(auth.require_session)):
        report = reports.get_report(report_id)
        if not report or not report['video_storage_key']:
            raise HTTPException(404, 'Not found')
        try:
            handle = app.state.storage_runtime.upload.open(report['video_storage_key'])
        except (OSError, ValueError):
            raise HTTPException(404, 'Not found') from None
        headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', 'Accept-Ranges': 'bytes'}
        try:
            total = os.fstat(handle.fileno()).st_size
        except OSError:
            handle.close()
            raise HTTPException(404, 'Not found') from None
        start, end, partial = 0, total - 1, False
        range_header = request.headers.get('range')
        if range_header:
            m = re.fullmatch(r'\s*bytes=(\d*)-(\d*)\s*', range_header)
            if m and (m.group(1) or m.group(2)) and ',' not in range_header:
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
                else:  # suffix range: last N bytes
                    start = max(total - int(m.group(2)), 0)
                if start >= total or start > end:
                    handle.close()
                    return Response(status_code=416, headers={**headers, 'Content-Range': f'bytes */{total}'})
                partial = True
            # Malformed or multi-range headers are ignored (RFC 9110): serve the full 200.
        length = end - start + 1 if total else 0
        headers['Content-Length'] = str(length)
        if partial:
            headers['Content-Range'] = f'bytes {start}-{end}/{total}'

        def body():
            try:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                handle.close()

        return StreamingResponse(body(), status_code=206 if partial else 200, media_type='video/mp4', headers=headers)

    def _read_attempt_evidence(attempt_id, evidence_ref):
        binding = reports.get_attempt_manifest(attempt_id)
        if binding is None:
            return app.state.storage_runtime.evidence.read(evidence_ref), False
        entry = next((f for f in binding['files'] if f['file_id'] == evidence_ref), None)
        if entry is None:
            raise PublicationError('evidence file not in committed manifest')
        with BundleReader(storage_path, binding['bundle_id'],
                          max_bytes=app.state.storage_runtime.evidence.max_bytes) as reader:
            manifest = reader.manifest
            data = manifest.to_bytes()
            if (manifest.attempt_id != attempt_id or manifest.digest != binding['manifest_digest']
                    or len(data) != binding['manifest_bytes']
                    or len(manifest.files) != binding['file_count']
                    or sum(f.byte_length for f in manifest.files) != binding['total_bytes']):
                raise PublicationError('committed manifest mismatch')
            return reader.read(evidence_ref, byte_length=entry['byte_length'], sha256=entry['sha256']), True

    def _serve_evidence(authorized: bool, attempt_id: str, evidence_ref: str):
        if not authorized:
            raise HTTPException(404, 'Not found')
        try:
            data, _ = _read_attempt_evidence(attempt_id, evidence_ref)
        except (OSError, ValueError, PublicationError):
            raise HTTPException(404, 'Not found') from None
        if not verify_ppm_bytes(data):
            raise HTTPException(404, 'Not found')
        return Response(
            content=data,
            media_type='image/x-portable-pixmap',
            headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'},
        )

    def _verify_current_result_integrity(current_result):
        """verified indicates referenced evidence format integrity, not provenance."""
        if current_result is None:
            return
        refs = {f['evidence_ref'] for f in current_result.get('evidence_frames', ())}
        refs.update(
            d['evidence_ref'] for d in current_result.get('detections', ())
            if d.get('evidence_ref') is not None
        )
        broken = []
        legacy = False
        for ref in sorted(refs):
            try:
                data, verified_manifest = _read_attempt_evidence(current_result['attempt_id'], ref)
                legacy = legacy or not verified_manifest
            except (OSError, ValueError, PublicationError):
                broken.append(ref)
                continue
            if not verify_ppm_bytes(data):
                broken.append(ref)
        if broken:
            current_result['evidence_integrity'] = 'corrupt_or_missing'
            current_result['verified'] = False
            current_result['broken_evidence_references'] = broken
        else:
            current_result['evidence_integrity'] = ('legacy_unverified' if legacy else 'verified') if refs else 'none'
            current_result['verified'] = bool(refs) and not legacy

    @app.get('/admin/reports/{report_id}/results')
    def report_results(report_id: str, _=Depends(auth.require_session)):
        result = reports.get_report_results(report_id)
        if result is None:
            raise HTTPException(404, 'Report not found')
        _verify_current_result_integrity(result.get('current_result'))
        return result

    @app.get('/admin/worker/status')
    def worker_status(_=Depends(auth.require_session)):
        worker = getattr(app.state, 'batch_worker', None)
        return {
            'ai_ready': False,
            'worker_configured': worker is not None,
            'detector_mode': getattr(app.state, 'detector_mode', 'unconfigured'),
            'worker': worker.status() if worker is not None else None,
            'last_recovery_report': worker.last_recovery_report if worker is not None else None,
        }

    @app.get('/admin/reports/{report_id}/evidence/{evidence_ref}')
    def report_evidence(report_id: str, evidence_ref: str, _=Depends(auth.require_session)):
        attempt_id = reports.authorized_report_evidence_attempt(report_id, evidence_ref)
        return _serve_evidence(
            attempt_id is not None,
            attempt_id,
            evidence_ref,
        )

    @app.get('/admin/attempts/{attempt_id}/evidence/{evidence_ref}')
    def attempt_evidence(attempt_id: str, evidence_ref: str, _=Depends(auth.require_session)):
        return _serve_evidence(
            reports.is_evidence_authorized_for_attempt(attempt_id, evidence_ref),
            attempt_id,
            evidence_ref,
        )

    @app.get('/admin/batches')
    def list_batches(_=Depends(auth.require_session)):
        return reports.list_batches()

    @app.get('/admin/counters')
    def admin_counters(_=Depends(auth.require_session)):
        return reports.get_counters()

    @app.post('/admin/reports/{report_id}/reviews', status_code=201)
    def submit_review(report_id: str, payload: ReviewPayload, _=Depends(auth.require_csrf)):
        try:
            return reports.submit_review(
                report_id,
                payload.attempt_id,
                payload.disposition,
                reviewer='admin',
                note=payload.note,
                detection_judgments=payload.detection_judgments,
                expected_review_id=payload.expected_review_id,
            )
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            if reports.get_report(report_id) is None:
                raise HTTPException(404, 'Report not found') from None
            raise HTTPException(422, str(exc)) from None

    @app.post('/admin/batches/start', status_code=201)
    def start_batch(_=Depends(auth.require_csrf)):
        worker = getattr(app.state, 'batch_worker', None)
        if worker is None:
            raise HTTPException(
                503,
                'Batch worker detector adapter is not configured; set POTHOLE_DEMO_FIXTURE_MODE=1 for simulated local demo or provide a detector adapter',
            )
        batch_id = secrets.token_hex(16)
        try:
            reports.start_batch(batch_id)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        worker.wake()
        return {'batch_id': batch_id, 'members': reports.members(batch_id)}

    @app.get('/admin/batches/{batch_id}')
    def batch_status(batch_id: str, _=Depends(auth.require_session)):
        status = reports.get_batch_status(batch_id)
        if status is None:
            raise HTTPException(404, 'Batch not found')
        return status

    @app.post('/admin/attempts/{attempt_id}/retry')
    def retry_attempt(attempt_id: str, _=Depends(auth.require_csrf)):
        worker = getattr(app.state, 'batch_worker', None)
        if worker is None:
            raise HTTPException(503, 'Batch worker not configured')
        try:
            reports.retry_attempt(attempt_id)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        worker.wake()
        return {'attempt_id': attempt_id, 'status': 'retry_queued'}

    @app.post('/admin/batches/{batch_id}/close')
    def close_batch(batch_id: str, _=Depends(auth.require_csrf)):
        try:
            reports.close_batch(batch_id)
        except BatchConflict as exc:
            raise HTTPException(409, str(exc)) from None
        return {'batch_id': batch_id, 'active': False}

    return app


def _configured_app():
    required = ('POTHOLE_ADMIN_PASSWORD_HASH', 'POTHOLE_DATABASE_PATH',
                'POTHOLE_PRIVATE_STORAGE_PATH')
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError('Missing required configuration: ' + ', '.join(missing))
    insecure_cookie = os.environ.get('POTHOLE_LOCAL_INSECURE_COOKIE', '0')
    if insecure_cookie not in ('0', '1'):
        raise RuntimeError('POTHOLE_LOCAL_INSECURE_COOKIE must be 0 or 1')
    demo_mode = os.environ.get('POTHOLE_DEMO_FIXTURE_MODE', '0')
    if demo_mode not in ('0', '1'):
        raise RuntimeError('POTHOLE_DEMO_FIXTURE_MODE must be 0 or 1')
    detector_adapter = None
    processing_config = None
    onnx_path = os.environ.get('POTHOLE_ONNX_MODEL_PATH')
    if onnx_path and demo_mode == '1':
        raise RuntimeError('POTHOLE_ONNX_MODEL_PATH and POTHOLE_DEMO_FIXTURE_MODE=1 are mutually exclusive')
    if onnx_path:
        from app.onnx_detector import OnnxPotholeDetector
        confidence = float(os.environ.get('POTHOLE_DETECTION_THRESHOLD', '0.25'))
        nms_iou = float(os.environ.get('POTHOLE_NMS_IOU', '0.45'))
        interval = float(os.environ.get('POTHOLE_SAMPLE_INTERVAL_SECONDS', '2.0'))
        detector_adapter = OnnxPotholeDetector(
            onnx_path, expected_sha256=os.environ.get('POTHOLE_ONNX_SHA256') or None,
            confidence=confidence, nms_iou=nms_iou)
        processing_config = ProcessingConfig(
            limits=VideoLimits(30_000_000, 60.0, 1920, 1080, 65, 1, 120.0),
            interval_seconds=interval,
            max_source_frames=3600,
            threshold=confidence,
            model_id=os.environ.get('POTHOLE_MODEL_ID', 'yolo-onnx-p08-v10-exp1'),
            weights_id='sha256:' + detector_adapter.sha256,
            config_id=f'onnx-conf{confidence:g}-nms{nms_iou:g}-640',
            dataset_id=os.environ.get('POTHOLE_DATASET_ID', 'p08-v10'),
            sampling_policy=f'time-{interval:g}s',
        )
    elif demo_mode == '1':
        detector_adapter = _DemoSimulatedDetector()
        processing_config = ProcessingConfig(
            limits=VideoLimits(30_000_000, 60.0, 1920, 1080, 35, 1, 60.0),
            interval_seconds=2.0,
            max_source_frames=3600,
            threshold=0.5,
            model_id='simulated-fixture',
            weights_id='simulated-none',
            config_id='demo-fixture-v1',
            dataset_id='none',
            sampling_policy='time-2.0s',
        )
    max_evidence_bytes = (
        max_ppm_evidence_bytes(processing_config.limits.max_width, processing_config.limits.max_height)
        if processing_config is not None else DEFAULT_MAX_EVIDENCE_BYTES
    )
    return create_app(
        os.environ[required[1]], os.environ[required[2]],
        AuthConfig(os.environ[required[0]], secure_cookie=insecure_cookie != '1'),
        max_evidence_bytes=max_evidence_bytes,
        detector_adapter=detector_adapter,
        processing_config=processing_config,
        detector_mode='simulated_fixture' if demo_mode == '1' else ('onnx_cpu' if onnx_path else 'unconfigured'),
    )


def _unconfigured_app():
    # Allow importing create_app for tests; an unconfigured server cannot start.
    @asynccontextmanager
    async def fail_startup(app):
        raise RuntimeError('Missing required configuration at import: '
                           'POTHOLE_ADMIN_PASSWORD_HASH, POTHOLE_DATABASE_PATH, '
                           'POTHOLE_PRIVATE_STORAGE_PATH; restart after configuring')
        yield

    return FastAPI(title='Pothole Inspection Foundation', lifespan=fail_startup)


app = _configured_app() if any(os.environ.get(name) for name in (
    'POTHOLE_ADMIN_PASSWORD_HASH', 'POTHOLE_DATABASE_PATH',
    'POTHOLE_PRIVATE_STORAGE_PATH', 'POTHOLE_LOCAL_INSECURE_COOKIE',
    'POTHOLE_DEMO_FIXTURE_MODE')) else _unconfigured_app()
