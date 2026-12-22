"""Synchronous and attempt-bound sampling, detection, and private evidence integration."""

from dataclasses import dataclass
import sqlite3

from app.attempt_publication import (
    AttemptBundleWriter,
    BundleReader,
    PublicationError,
)
from app.batch_store import BatchConflict, BatchStore, ProcessingContextError
from app.contracts import DetectorError
from app.frame_evidence import detect_and_save_frame_evidence, detect_frame_evidence
from app.storage_quota import QuotaUnavailable, StorageRuntime
from app.video_processing import (
    TimeSamplingReport,
    VideoError,
    sample_video_time,
    sample_video_time_fd,
)


@dataclass(frozen=True)
class FrameEvidence:
    detections: tuple
    reference: str


@dataclass(frozen=True)
class VideoEvidenceResult:
    coverage: TimeSamplingReport
    frames: tuple[FrameEvidence, ...]

    @property
    def complete(self):
        return self.coverage.coverage_complete()


@dataclass(frozen=True)
class AttemptEvidenceResult:
    attempt_id: str
    batch_id: str
    report_id: str
    coverage: TimeSamplingReport
    frames: tuple[FrameEvidence, ...]

    @property
    def complete(self):
        return self.coverage.coverage_complete()


class VideoEvidenceError(Exception):
    def __init__(self, partial_frames, *, coverage=None, message='video evidence processing failed; partial evidence may remain'):
        super().__init__(message)
        self.partial_frames = tuple(partial_frames)
        self.coverage = coverage


class _BundleEvidenceStore:
    """Expose committed bundle bytes through the publish-time evidence contract.

    ``BatchStore.publish_attempt`` reads each reference once with no further
    arguments and verifies the PPM header itself, so the adapter resolves the
    reference through the sealed manifest and returns verified raw bytes.
    """

    def __init__(self, writer):
        self._writer = writer

    def read(self, reference):
        try:
            return self._writer.read(reference)
        except PublicationError as exc:
            raise ValueError(f'evidence verification failed: {exc}') from exc


def _sanitize_error(exc):
    if isinstance(exc, VideoError):
        detail = str(exc).strip()
        return f'video error: {detail[:120]}' if detail else 'video processing failed'
    if isinstance(exc, QuotaUnavailable):
        return 'storage quota exhausted'
    if isinstance(exc, PublicationError):
        return 'evidence storage publication failed'
    if isinstance(exc, DetectorError):
        return 'detector processing failed'
    if isinstance(exc, OSError):
        return 'storage or media read failed'
    return 'video evidence processing failed'


def process_video_evidence(path, limits, interval_seconds, max_source_frames,
                           adapter, threshold, runtime):
    """Return coverage explicitly; failed calls expose saved references, not rollback.

    The sampler's deadline cannot interrupt detector or storage callbacks. A
    process crash or an error after a store write may still orphan evidence.
    """
    if not isinstance(runtime, StorageRuntime):
        raise ValueError('shared storage runtime required')
    frames = []

    def save(image):
        detections, reference = detect_and_save_frame_evidence(
            image, adapter, threshold, runtime.evidence)
        frames.append(FrameEvidence(detections, reference))

    try:
        coverage = sample_video_time(path, limits, interval_seconds, save,
                                     max_source_frames=max_source_frames)
    except Exception as exc:
        raise VideoEvidenceError(frames) from exc
    return VideoEvidenceResult(coverage, tuple(frames))


def process_attempt_video(store, runtime, attempt_id, worker, limits,
                          interval_seconds, max_source_frames, adapter,
                          threshold, *, lease_token=None, on_frame=None,
                          should_cancel=None, now=None, before_publish=None,
                          lease_lost=None, publication_allowed=None):
    """Run authorized P05 pipeline for a claimed attempt and publish only complete results.

    Pre-checks attempt ownership, consent, and opaque source key; opens source via
    StorageRuntime.upload; samples and detects on the same frame; persists partial
    evidence references on failure; rejects incomplete coverage or missing evidence
    before publication. Filesystem writes and SQLite commits are not cross-system
    atomic: a crash after saving evidence can leave unreferenced files for manual
    reconciliation without automatic deletion.
    """
    if not isinstance(store, BatchStore):
        raise ValueError('BatchStore required')
    if not isinstance(runtime, StorageRuntime):
        raise ValueError('shared storage runtime required')

    frames = []
    frame_records = []
    writer = None

    def record_failure(message, *, status='failed', coverage=None, retain_frames=True):
        if callable(lease_lost) and lease_lost():
            if writer is not None:
                writer.discard()
                writer.close()
            raise BatchConflict('worker lease renewal failed')
        if coverage is not None and not coverage.samples:
            # The schema requires samples > 0, so a run that decoded nothing stores no
            # coverage; ``message`` carries the verdict.
            coverage = None
        manifest = None
        try:
            if writer is not None and frame_records and retain_frames:
                try:
                    manifest = writer.manifest
                    if manifest is None:
                        manifest = writer.seal()
                    if writer.storage_dir is None:
                        writer.finalize()
                except BatchConflict:
                    raise
                except Exception:
                    # Unpublished partial evidence must not prevent fenced failure recording.
                    manifest = None
                    retain_frames = False
                    message = 'evidence publication failed'
            store.fail_attempt_with_evidence(
                attempt_id, worker, status, message,
                frame_evidence=frame_records if retain_frames else (), coverage=coverage, manifest=manifest,
                lease_token=lease_token, now=now,
            )
        finally:
            if writer is not None:
                writer.discard()
                writer.close()

    try:
        context = store.get_processing_context(
            attempt_id, worker, lease_token=lease_token,
            now=now() if callable(now) else now,
        )
    except BatchConflict:
        raise
    except ProcessingContextError as exc:
        msg = str(exc) or 'report source or consent unavailable'
        record_failure(msg)
        raise VideoEvidenceError(frames, message=msg) from exc
    except Exception as exc:
        record_failure('processing context error')
        raise VideoEvidenceError(frames, message='processing context error') from exc

    try:
        source_handle = runtime.upload.open(context['video_storage_key'])
    except (OSError, ValueError) as exc:
        record_failure('source video unavailable')
        raise VideoEvidenceError(frames, message='source video unavailable') from exc

    try:
        with source_handle:
            writer = AttemptBundleWriter(
                runtime.evidence.root, attempt_id,
                max_bytes=runtime.evidence.max_bytes, quota=runtime.quota,
            )
            def save(image):
                detections, ppm = detect_frame_evidence(image, adapter, threshold)
                reference = writer.add_frame(ppm, frame_index=image.metadata.index)
                frames.append(FrameEvidence(detections, reference))
                frame_records.append((image.metadata.index, image.metadata.timestamp_ms, reference))
                if on_frame is not None:
                    on_frame(image.metadata, reference)

            coverage = sample_video_time_fd(
                source_handle.fileno(), limits, interval_seconds, save,
                max_source_frames=max_source_frames, should_cancel=should_cancel,
            )
    except BatchConflict:
        if writer is not None:
            writer.discard()
            writer.close()
        raise
    except Exception as exc:
        cancelled = callable(should_cancel) and should_cancel()
        message = 'worker shutdown cancelled attempt' if cancelled else _sanitize_error(exc)
        try:
            record_failure(message, status='interrupted' if cancelled else 'failed')
        except BatchConflict:
            raise
        except Exception as record_error:
            raise VideoEvidenceError(
                frames, message='evidence processing and failure recording failed'
            ) from record_error
        raise VideoEvidenceError(frames, message=message) from exc

    if callable(should_cancel) and should_cancel():
        record_failure('worker shutdown cancelled attempt', status='interrupted', coverage=coverage)
        raise VideoEvidenceError(frames, coverage=coverage, message='worker shutdown cancelled attempt')

    if not coverage.coverage_complete():
        record_failure('incomplete temporal coverage', coverage=coverage)
        raise VideoEvidenceError(
            frames, coverage=coverage, message='incomplete temporal coverage'
        )

    detection_entries = []
    for frame_ev in frames:
        for det_index, detection in enumerate(frame_ev.detections):
            det_id = f'{attempt_id}:{detection.frame.index}:{det_index}'
            detection_entries.append((det_id, detection, frame_ev.reference))

    try:
        manifest = writer.seal()
        writer.finalize()
    except Exception as exc:
        try:
            record_failure('evidence publication failed', retain_frames=False)
        except BatchConflict:
            raise
        except Exception as record_error:
            raise VideoEvidenceError(frames, message='evidence publication and failure recording failed') from record_error
        raise VideoEvidenceError(frames, message='evidence publication failed') from exc
    except BaseException:
        writer.discard()
        writer.close()
        raise

    try:
        if before_publish is not None:
            before_publish()
        # The worker's admission decision is serialized with stop(), not with
        # the database commit. An admitted publication may finish after stop.
        allowed = (publication_allowed() if publication_allowed is not None
                   else not (callable(should_cancel) and should_cancel()))
        if not allowed:
            record_failure('worker shutdown cancelled attempt', status='interrupted', coverage=coverage)
            raise VideoEvidenceError(frames, coverage=coverage, message='worker shutdown cancelled attempt')
        store.publish_verified_attempt(
            attempt_id, worker, detection_entries,
            coverage=coverage, frame_evidence=frame_records,
            evidence_store=_BundleEvidenceStore(writer), manifest=manifest,
            lease_token=lease_token, now=now,
        )
    except BatchConflict:
        raise
    except (sqlite3.Error, ValueError) as exc:
        if isinstance(exc, sqlite3.Error):
            # An exception from commit does not establish that it rolled back.
            # Read the exact attempt and manifest together before any failure write.
            with store.connect() as conn:
                row = conn.execute(
                    'SELECT a.status, m.manifest_digest, c.attempt_id '
                    'FROM attempts a LEFT JOIN attempt_manifests m ON m.attempt_id=a.id '
                    'LEFT JOIN current_results c ON c.report_id=a.report_id '
                    'WHERE a.id=?', (attempt_id,),
                ).fetchone()
            if row and row[0] == 'succeeded' and row[1] == manifest.digest and row[2] == attempt_id:
                return AttemptEvidenceResult(attempt_id, context['batch_id'], context['report_id'],
                                             coverage, tuple(frames))
            if row is None or row[0] != 'processing':
                raise BatchConflict('publication outcome cannot be established') from exc
        msg = 'evidence verification failed' if 'evidence verification' in str(exc) else 'result publication failed'
        record_failure(msg, coverage=coverage, retain_frames=False)
        raise VideoEvidenceError(
            frames, coverage=coverage, message=msg
        ) from exc
    finally:
        writer.close()

    return AttemptEvidenceResult(
        attempt_id=attempt_id,
        batch_id=context['batch_id'],
        report_id=context['report_id'],
        coverage=coverage,
        frames=tuple(frames),
    )
