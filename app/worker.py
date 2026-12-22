"""Single-worker durable batch execution, lease heartbeat, and startup recovery."""

from dataclasses import dataclass
import math
import secrets
import sqlite3
import threading
import time

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.detector import ImageDetector
from app.storage_quota import StorageRuntime
from app.upload_reconciliation import combined_inventory
from app.publication_reconciliation import inventory_publication
from app.video_evidence import VideoEvidenceError, process_attempt_video
from app.video_processing import VideoLimits


@dataclass(frozen=True)
class ProcessingConfig:
    limits: VideoLimits
    interval_seconds: float
    max_source_frames: int
    threshold: float
    model_id: str
    weights_id: str
    config_id: str
    dataset_id: str
    sampling_policy: str
    lease_ttl_seconds: float = 30.0
    auto_close_all_succeeded: bool = True

    def __post_init__(self):
        if not isinstance(self.limits, VideoLimits):
            raise ValueError('explicit VideoLimits required')
        if (type(self.interval_seconds) not in (int, float)
                or not math.isfinite(self.interval_seconds)
                or self.interval_seconds < 1e-9):
            raise ValueError('valid interval_seconds required')
        if type(self.max_source_frames) is not int or self.max_source_frames <= 0:
            raise ValueError('positive max_source_frames required')
        if (type(self.threshold) not in (int, float)
                or not math.isfinite(self.threshold)
                or not 0 <= self.threshold <= 1):
            raise ValueError('threshold must be in [0, 1]')
        if (type(self.lease_ttl_seconds) not in (int, float)
                or not math.isfinite(self.lease_ttl_seconds)
                or self.lease_ttl_seconds <= 0):
            raise ValueError('positive lease_ttl_seconds required')
        for value in (self.model_id, self.weights_id, self.config_id,
                      self.dataset_id, self.sampling_policy):
            if not isinstance(value, str) or not value.strip():
                raise ValueError('nonempty provenance strings required')


@dataclass(frozen=True)
class WorkerStepResult:
    attempt_id: str
    batch_id: str
    report_id: str
    status: str
    frame_count: int = 0
    error: str | None = None


class BatchWorker:
    """Sequential batch worker sharing one StorageRuntime with lease heartbeat and recovery."""

    def __init__(self, store: BatchStore, runtime: StorageRuntime,
                 adapter: ImageDetector, config: ProcessingConfig, *,
                 worker_id: str | None = None, clock=time.time):
        if not isinstance(store, BatchStore):
            raise ValueError('BatchStore required')
        if not isinstance(runtime, StorageRuntime):
            raise ValueError('StorageRuntime required')
        if not isinstance(adapter, ImageDetector):
            raise ValueError('ImageDetector adapter required')
        if not isinstance(config, ProcessingConfig):
            raise ValueError('ProcessingConfig required')
        self.store = store
        self.runtime = runtime
        self.adapter = adapter
        self.config = config
        self.worker_id = worker_id or f'worker-{secrets.token_hex(6)}'
        self._clock = clock
        self._run_lock = threading.Lock()
        self._cond = threading.Condition()
        self._stop = False
        self._woken = False
        self._thread = None
        self._state = 'idle'
        self._last_error = None
        self._on_stopped = None
        self.last_recovery_report = None

    def status(self) -> dict:
        with self._cond:
            alive = self._thread is not None and self._thread.is_alive()
            return {
                'worker_id': self.worker_id,
                'state': self._state,
                'thread_alive': alive,
                'last_error': self._last_error,
            }

    def set_on_stopped(self, callback):
        """Register a callback invoked once the background thread stops; runs immediately if stopped."""
        run_now = False
        with self._cond:
            if self._thread is None or not self._thread.is_alive():
                run_now = True
            else:
                self._on_stopped = callback
        if run_now and callback is not None:
            callback()

    def recover_on_startup(self, *, force_startup: bool = True):
        """Classify abandoned processing work as interrupted and reconcile committed evidence read-only."""
        with self._run_lock:
            interrupted = self.store.reconcile_interrupted(
                force_startup=force_startup,
                now=self._clock,
            )
            storage_report = combined_inventory(
                self.runtime.evidence.root,
                self.store.path,
                max_evidence_bytes=self.runtime.evidence.max_bytes,
                check_ppm=True,
            )
            publication = inventory_publication(self.runtime.evidence.root, self.store)
            report = {**interrupted, **storage_report, 'publication_inventory': {
                'orphan_bundles': publication[0],
                'staged_bundles': publication[1],
                'legacy_files': publication[2],
            }}
            self.last_recovery_report = report
            return report

    def _build_provenance(self, batch_id: str, report_id: str) -> AttemptProvenance:
        return AttemptProvenance(
            report_id=report_id,
            batch_id=batch_id,
            attempt_id=secrets.token_hex(16),
            model_id=self.config.model_id,
            weights_id=self.config.weights_id,
            config_id=self.config.config_id,
            dataset_id=self.config.dataset_id,
            sampling_policy=self.config.sampling_policy,
        )

    def run_once(self) -> WorkerStepResult | None:
        """Acquire the singleton worker lease, process at most one queued item, and release."""
        with self._run_lock:
            lease_token = secrets.token_hex(16)
            self.store.acquire_worker_lease(
                self.worker_id, lease_token,
                ttl_seconds=self.config.lease_ttl_seconds, now=self._clock,
            )
            hb_stop = threading.Event()
            lease_lost = threading.Event()
            hb_thread = None
            try:
                batch_id = self.store.active_batch_id()
                if batch_id is None:
                    return None
                record = self.store.claim_next_attempt(
                    batch_id, self.worker_id, lease_token, self._build_provenance,
                    ttl_seconds=self.config.lease_ttl_seconds, now=self._clock,
                )
                if record is None:
                    if self.config.auto_close_all_succeeded:
                        counts = self.store.batch_counts(batch_id)
                        if (counts['queued'] == 0 and counts['processing'] == 0
                                and counts['failed'] == 0 and counts['interrupted'] == 0):
                            try:
                                self.store.close_batch(batch_id)
                            except BatchConflict:
                                pass
                    return None

                def renew(_frame=None, _ref=None):
                    if lease_lost.is_set():
                        raise BatchConflict('worker lease renewal failed')
                    try:
                        self.store.renew_worker_lease(
                            self.worker_id, lease_token,
                            ttl_seconds=self.config.lease_ttl_seconds,
                            attempt_id=record.attempt_id, now=self._clock,
                        )
                    except Exception as exc:
                        lease_lost.set()
                        with self._cond:
                            self._last_error = {'error': 'worker lease renewal failed'}
                        raise BatchConflict('worker lease renewal failed') from exc

                hb_interval = max(0.01, min(self.config.lease_ttl_seconds / 3.0, 5.0))

                def heartbeat():
                    while not hb_stop.wait(hb_interval):
                        try:
                            renew()
                        except Exception:
                            break

                hb_thread = threading.Thread(
                    target=heartbeat, name=f'{self.worker_id}-hb', daemon=True
                )
                hb_thread.start()

                def before_publish():
                    hb_stop.set()
                    hb_thread.join()
                    renew()

                def publication_allowed():
                    # Admission and stop's flag update share this lock. Once
                    # admitted, an in-flight SQLite publication may complete.
                    with self._cond:
                        return not self._stop and not lease_lost.is_set()

                try:
                    outcome = process_attempt_video(
                        self.store, self.runtime, record.attempt_id, self.worker_id,
                        self.config.limits, self.config.interval_seconds,
                        self.config.max_source_frames, self.adapter, self.config.threshold,
                        lease_token=lease_token, on_frame=renew,
                        should_cancel=lambda: self._stop or lease_lost.is_set(), now=self._clock,
                        before_publish=before_publish,
                        lease_lost=lease_lost.is_set,
                        publication_allowed=publication_allowed,
                    )
                    return WorkerStepResult(
                        attempt_id=record.attempt_id,
                        batch_id=record.batch_id,
                        report_id=record.report_id,
                        status='succeeded',
                        frame_count=len(outcome.frames),
                    )
                except VideoEvidenceError as exc:
                    return WorkerStepResult(
                        attempt_id=record.attempt_id,
                        batch_id=record.batch_id,
                        report_id=record.report_id,
                        status='interrupted' if (self._stop or lease_lost.is_set()) and 'cancelled' in str(exc) else 'failed',
                        frame_count=len(exc.partial_frames),
                        error=str(exc),
                    )
                except BatchConflict as exc:
                    return WorkerStepResult(
                        attempt_id=record.attempt_id,
                        batch_id=record.batch_id,
                        report_id=record.report_id,
                        status='conflict',
                        error=str(exc),
                    )
                except Exception:
                    hb_stop.set()
                    hb_thread.join()
                    if lease_lost.is_set():
                        return WorkerStepResult(
                            attempt_id=record.attempt_id,
                            batch_id=record.batch_id,
                            report_id=record.report_id,
                            status='conflict',
                            error='worker lease renewal failed',
                        )
                    try:
                        self.store.fail_attempt_with_evidence(
                            record.attempt_id, self.worker_id, 'failed',
                            'unexpected worker processing error',
                            lease_token=lease_token, now=self._clock,
                        )
                    except BatchConflict as conflict_exc:
                        return WorkerStepResult(
                            attempt_id=record.attempt_id,
                            batch_id=record.batch_id,
                            report_id=record.report_id,
                            status='conflict',
                            error=str(conflict_exc),
                        )
                    except Exception:
                        diag = {
                            'batch_id': record.batch_id,
                            'report_id': record.report_id,
                            'attempt_id': record.attempt_id,
                            'error': 'unexpected error; persistence failed',
                        }
                        with self._cond:
                            self._last_error = diag
                        return WorkerStepResult(
                            attempt_id=record.attempt_id,
                            batch_id=record.batch_id,
                            report_id=record.report_id,
                            status='error',
                            error='unexpected error; persistence failed',
                        )
                    return WorkerStepResult(
                        attempt_id=record.attempt_id,
                        batch_id=record.batch_id,
                        report_id=record.report_id,
                        status='failed',
                        error='unexpected worker processing error',
                    )
            finally:
                hb_stop.set()
                if hb_thread is not None:
                    hb_thread.join()
                self.store.release_worker_lease(self.worker_id, lease_token)

    def run_until_idle(self, *, max_steps: int = 10_000) -> list[WorkerStepResult]:
        if type(max_steps) is not int or max_steps <= 0:
            raise ValueError('positive max_steps required')
        results = []
        for _ in range(max_steps):
            if self._stop:
                break
            step = self.run_once()
            if step is None:
                break
            results.append(step)
            if step.status in ('error', 'conflict'):
                break
        return results

    def start_background(self):
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._state = 'running'
            self.recover_on_startup(force_startup=True)
            self._woken = self.store.active_batch_id() is not None
            self._thread = threading.Thread(target=self._loop, name=self.worker_id, daemon=True)
            self._thread.start()

    def wake(self):
        with self._cond:
            self._woken = True
            self._cond.notify_all()

    def stop(self, timeout: float = 10.0) -> bool:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            with self._cond:
                if thread.is_alive():
                    self._state = 'timed_out'
                    return False
                self._thread = None
                self._state = 'stopped'
                return True
        with self._cond:
            self._state = 'stopped'
        return True

    def _loop(self):
        callback = None
        # A wake permits three retries after transient I/O failures; a new wake
        # starts a fresh budget. Unknown exceptions require an explicit wake.
        retry_delays = (0.1, 0.2, 0.4)
        try:
            while True:
                with self._cond:
                    while not self._woken and not self._stop:
                        self._cond.wait(timeout=0.5)
                    if self._stop:
                        return
                    self._woken = False
                for retry in range(len(retry_delays) + 1):
                    try:
                        results = self.run_until_idle()
                        if results and results[-1].status in ('conflict', 'error'):
                            raise BatchConflict('worker step requires retry')
                        break
                    except Exception as exc:
                        transient = isinstance(exc, (BatchConflict, OSError, sqlite3.OperationalError))
                        with self._cond:
                            self._last_error = {
                                'error': 'worker loop iteration failed',
                                'type': type(exc).__name__,
                                'retry_exhausted': not transient or retry == len(retry_delays),
                            }
                            if not transient or retry == len(retry_delays):
                                break
                            self._cond.wait_for(lambda: self._stop or self._woken,
                                                timeout=retry_delays[retry])
                            if self._stop:
                                return
                            if self._woken:
                                break
                        if isinstance(exc, BatchConflict):
                            try:
                                self.store.reconcile_interrupted(force_startup=False, now=self._clock)
                            except (BatchConflict, OSError, sqlite3.OperationalError):
                                pass
        finally:
            with self._cond:
                self._thread = None
                self._state = 'stopped'
                callback = self._on_stopped
                self._on_stopped = None
            if callback is not None:
                callback()
