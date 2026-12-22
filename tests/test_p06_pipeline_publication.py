"""P06 C3: the attempt pipeline publishes a sealed bundle, never loose frames."""

import subprocess

import pytest

from app.attempt_publication import BundleReader, bundle_token
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection
from app.publication_reconciliation import inventory_publication
from app.storage_quota import StorageRuntime
from app.video_evidence import VideoEvidenceError, process_attempt_video
from app.video_processing import VideoLimits

LIMITS = VideoLimits(100_000, 10, 64, 64, 10, 1, 10)


class SyntheticDetector:
    simulated = True

    def __init__(self, *, fail_on_index=None):
        self.fail_on_index = fail_on_index

    def detect(self, image):
        if self.fail_on_index is not None and image.metadata.index == self.fail_on_index:
            raise RuntimeError('injected detector failure')
        return [Detection(image.metadata, 'pothole', 0.85, (1, 1, 8, 8))]


@pytest.fixture
def h264_video(tmp_path):
    path = tmp_path / 'sample.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
         'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
         '-threads', '1', '-pix_fmt', 'yuv420p', str(path)],
        check=True, timeout=15,
    )
    return path


def _setup(tmp_path, video_path, *, max_storage=400_000):
    storage_root = tmp_path / 'private'
    storage_root.mkdir(mode=0o700, exist_ok=True)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    runtime = StorageRuntime(
        storage_root, max_storage_bytes=max_storage, max_entries=200,
        max_upload_bytes=100_000, max_evidence_bytes=20_000,
    )
    with video_path.open('rb') as handle:
        video_key = runtime.upload.save(handle, lambda ref: _insert_report(store, 'r1', ref))
    store.select('r1')
    store.start_batch('b1')
    store.claim_attempt(
        AttemptProvenance('r1', 'b1', 'a1', 'fixture', 'fixture-w', 'cfg-1', 'none', 'time-1.0s'),
        'worker-1',
    )
    return store, runtime, storage_root


def _insert_report(store, report_id, video_key):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, video_storage_key, "
            "size_bytes, created_at) VALUES (?, 'Road A', '2026-11-30', '2026-11-30T00:00:00Z', ?, "
            "100, '2026-11-30T00:00:00Z')",
            (report_id, video_key),
        )
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def _run(store, runtime, **kwargs):
    return process_attempt_video(
        store, runtime, 'a1', 'worker-1', LIMITS, 1.0, 10,
        kwargs.pop('adapter', SyntheticDetector()), 0.5, **kwargs,
    )


def _evidence_refs(store):
    with store.connect() as conn:
        return [row[0] for row in
                conn.execute('SELECT evidence_ref FROM detection_evidence ORDER BY evidence_ref')]


def _attempt_status(store):
    with store.connect() as conn:
        return conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0]


def _bundle_dirs(storage_root):
    bundles = storage_root / 'bundles'
    return sorted(entry.name for entry in bundles.iterdir()) if bundles.is_dir() else []


def _staging_dirs(storage_root):
    staging = storage_root / 'staging'
    return sorted(entry.name for entry in staging.iterdir()) if staging.is_dir() else []


def test_writer_construction_failure_records_storage_error_and_closes_source(tmp_path, h264_video, monkeypatch):
    from app.attempt_publication import PublicationError
    import app.video_evidence as video_evidence

    store, runtime, _ = _setup(tmp_path, h264_video)
    opened = []
    original_open = runtime.upload.open

    def track_open(*args, **kwargs):
        handle = original_open(*args, **kwargs)
        opened.append(handle)
        return handle

    def fail_writer(*args, **kwargs):
        raise PublicationError('private storage directory unavailable')

    monkeypatch.setattr(runtime.upload, 'open', track_open)
    monkeypatch.setattr(video_evidence, 'AttemptBundleWriter', fail_writer)
    try:
        with pytest.raises(VideoEvidenceError):
            _run(store, runtime)
        assert opened and opened[0].closed
        with store.connect() as conn:
            status, error = conn.execute("SELECT status, error FROM attempts WHERE id='a1'").fetchone()
        assert status == 'failed'
        assert 'storage' in error.lower() or 'publication' in error.lower()
    finally:
        runtime.close()


def test_constructor_and_failure_recording_errors_are_sanitized(tmp_path, h264_video, monkeypatch):
    import app.video_evidence as pipeline
    from app.attempt_publication import PublicationError

    store, runtime, _ = _setup(tmp_path, h264_video)
    opened = []
    original_open = runtime.upload.open

    def track_open(*args, **kwargs):
        handle = original_open(*args, **kwargs)
        opened.append(handle)
        return handle

    def fail_writer(*args, **kwargs):
        raise PublicationError('/private/writer-secret')

    def fail_record(*args, **kwargs):
        raise RuntimeError('/private/database-secret')

    monkeypatch.setattr(runtime.upload, 'open', track_open)
    monkeypatch.setattr(pipeline, 'AttemptBundleWriter', fail_writer)
    monkeypatch.setattr(store, 'fail_attempt_with_evidence', fail_record)
    try:
        with pytest.raises(VideoEvidenceError) as caught:
            _run(store, runtime)
        assert 'secret' not in str(caught.value)
        assert isinstance(caught.value.__cause__, RuntimeError)
        assert isinstance(caught.value.__cause__.__context__, PublicationError)
        assert opened and opened[0].closed
        assert _attempt_status(store) == 'processing'
        assert store.get_attempt_manifest('a1') is None
    finally:
        runtime.close()


@pytest.mark.parametrize('phase', ['seal', 'finalize'])
def test_partial_failure_publication_fault_still_records_failure(tmp_path, h264_video, monkeypatch, phase):
    from app.attempt_publication import AttemptBundleWriter

    store, runtime, _ = _setup(tmp_path, h264_video)

    def fail_publication(writer):
        raise OSError('/private/publication-secret')

    monkeypatch.setattr(AttemptBundleWriter, phase, fail_publication)
    try:
        with pytest.raises(VideoEvidenceError) as caught:
            _run(store, runtime, adapter=SyntheticDetector(fail_on_index=2))
        assert 'secret' not in str(caught.value)
        assert _attempt_status(store) == 'failed'
        assert store.get_attempt_manifest('a1') is None
        assert _evidence_refs(store) == []
        with store.connect() as conn:
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
    finally:
        runtime.close()


def test_publication_and_failure_recording_errors_are_both_preserved(tmp_path, h264_video, monkeypatch):
    from app.attempt_publication import AttemptBundleWriter

    store, runtime, _ = _setup(tmp_path, h264_video)
    def fail_seal(writer):
        raise OSError('publication fault')
    def fail_record(*args, **kwargs):
        raise RuntimeError('database fault')
    monkeypatch.setattr(AttemptBundleWriter, 'seal', fail_seal)
    monkeypatch.setattr(store, 'fail_attempt_with_evidence', fail_record)
    with pytest.raises(VideoEvidenceError) as caught:
        _run(store, runtime)
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert isinstance(caught.value.__cause__.__context__, OSError)
    assert _attempt_status(store) == 'processing'
    runtime.close()


@pytest.mark.parametrize('phase', ['seal', 'finalize'])
def test_publication_io_failure_marks_attempt_failed(tmp_path, h264_video, monkeypatch, phase):
    from app.attempt_publication import AttemptBundleWriter

    store, runtime, storage_root = _setup(tmp_path, h264_video)
    original = getattr(AttemptBundleWriter, phase)

    def fail(writer):
        if phase == 'finalize':
            original(writer)
        raise OSError('injected publication failure')

    monkeypatch.setattr(AttemptBundleWriter, phase, fail)
    with pytest.raises(VideoEvidenceError):
        _run(store, runtime)
    assert _attempt_status(store) == 'failed'
    assert store.get_attempt_manifest('a1') is None
    assert _evidence_refs(store) == []
    if phase == 'finalize':
        assert _bundle_dirs(storage_root) == [bundle_token('a1')]
    runtime.close()


def test_pipeline_publishes_one_sealed_bundle(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)
    result = _run(store, runtime)

    assert result.complete is True
    assert _attempt_status(store) == 'succeeded'

    manifest = store.get_attempt_manifest('a1')
    assert manifest is not None
    assert manifest['file_count'] == len(result.frames) == 2
    assert manifest['bundle_id'] == bundle_token('a1')

    token = bundle_token('a1')
    assert _bundle_dirs(storage_root) == [token]
    assert _staging_dirs(storage_root) == []

    refs = _evidence_refs(store)
    assert len(refs) == 2
    assert set(refs) == {entry['file_id'] for entry in manifest['files']}

    on_disk = sorted(entry.name for entry in (storage_root / 'bundles' / token).iterdir())
    assert set(refs) <= set(on_disk)

    reader = BundleReader(storage_root, token, max_bytes=20_000)
    try:
        for entry in manifest['files']:
            data = reader.read(entry['file_id'], byte_length=entry['byte_length'],
                               sha256=entry['sha256'])
            assert data.startswith(b'P6\n32 24\n255\n')
    finally:
        reader.close()
    runtime.close()


def test_detector_failure_preserves_partial_bundle_without_current_result(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)
    with pytest.raises(VideoEvidenceError):
        _run(store, runtime, adapter=SyntheticDetector(fail_on_index=2))

    assert _attempt_status(store) == 'failed'
    manifest = store.get_attempt_manifest('a1')
    assert manifest is not None
    assert _bundle_dirs(storage_root) == [manifest['bundle_id']]
    assert _staging_dirs(storage_root) == []
    assert _evidence_refs(store) == []
    refs = {entry['file_id'] for entry in manifest['files']}
    assert refs == {frame['evidence_ref'] for frame in store.get_report_results('r1')['attempts'][0]['evidence_frames']}
    with BundleReader(storage_root, manifest['bundle_id'], max_bytes=20_000) as reader:
        for entry in manifest['files']:
            assert reader.read(entry['file_id'], byte_length=entry['byte_length'], sha256=entry['sha256']).startswith(b'P6\n32 24\n255\n')
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
    runtime.close()


def test_failure_between_finalize_and_commit_leaves_reported_orphan(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)

    def crash_before_commit():
        raise RuntimeError('injected crash after finalize')

    with pytest.raises(RuntimeError):
        _run(store, runtime, before_publish=crash_before_commit)

    token = bundle_token('a1')
    assert _bundle_dirs(storage_root) == [token]
    assert _staging_dirs(storage_root) == []
    assert store.get_attempt_manifest('a1') is None
    assert _attempt_status(store) == 'processing'
    assert _evidence_refs(store) == []

    report = inventory_publication(storage_root, store)
    assert report.orphan_bundles == (token,)
    assert report.staged_bundles == ()
    assert (storage_root / 'bundles' / token).is_dir()
    runtime.close()


def test_republish_after_success_is_rejected_without_new_bundle(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)
    _run(store, runtime)
    first = store.get_attempt_manifest('a1')

    with pytest.raises(BatchConflict):
        _run(store, runtime)

    assert store.get_attempt_manifest('a1') == first
    assert _bundle_dirs(storage_root) == [bundle_token('a1')]
    assert len(_evidence_refs(store)) == 2
    runtime.close()


def test_lost_ownership_before_commit_is_fenced_and_leaves_orphan(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)

    def steal_attempt(metadata, reference):
        with store.connect() as conn:
            conn.execute("UPDATE attempts SET worker='worker-2' WHERE id='a1'")

    with pytest.raises(BatchConflict):
        _run(store, runtime, on_frame=steal_attempt)

    assert store.get_attempt_manifest('a1') is None
    assert _evidence_refs(store) == []
    assert _bundle_dirs(storage_root) == [bundle_token('a1')]
    runtime.close()


def test_incomplete_coverage_preserves_partial_bundle_without_current_result(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)
    with pytest.raises(VideoEvidenceError) as excinfo:
        process_attempt_video(
            store, runtime, 'a1', 'worker-1', LIMITS, 0.25, 4,
            SyntheticDetector(), 0.5,
        )

    assert 'incomplete temporal coverage' in str(excinfo.value)
    assert _attempt_status(store) == 'failed'
    manifest = store.get_attempt_manifest('a1')
    assert manifest is not None
    assert _bundle_dirs(storage_root) == [manifest['bundle_id']]
    assert _staging_dirs(storage_root) == []
    assert _evidence_refs(store) == []
    assert {entry['file_id'] for entry in manifest['files']} == {
        frame['evidence_ref'] for frame in store.get_report_results('r1')['attempts'][0]['evidence_frames']
    }
    with BundleReader(storage_root, manifest['bundle_id'], max_bytes=20_000) as reader:
        for entry in manifest['files']:
            assert reader.read(entry['file_id'], byte_length=entry['byte_length'], sha256=entry['sha256']).startswith(b'P6\n32 24\n255\n')
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
    runtime.close()


def test_reconciliation_reports_legacy_and_staging_without_touching_them(tmp_path, h264_video):
    store, runtime, storage_root = _setup(tmp_path, h264_video)
    legacy = storage_root / ('a' * 64)
    legacy.write_bytes(b'P6\n1 1\n255\n\x00\x00\x00')
    staging = storage_root / 'staging' / ('b' * 32)
    staging.mkdir(mode=0o700)
    (staging / ('c' * 64)).write_bytes(b'P6\n1 1\n255\n\x00\x00\x00')

    before = sorted(str(path.relative_to(storage_root)) for path in storage_root.rglob('*'))
    report = inventory_publication(storage_root, store)
    after = sorted(str(path.relative_to(storage_root)) for path in storage_root.rglob('*'))

    assert before == after
    assert report.legacy_files == (legacy.name,)
    assert report.staged_bundles == (('b' * 32),)
    assert report.orphan_bundles == ()
    assert legacy.read_bytes().startswith(b'P6\n1 1\n255\n')
    runtime.close()
