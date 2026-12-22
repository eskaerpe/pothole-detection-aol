import errno
import os
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.attempt_publication import AttemptBundleWriter, BundleReader
from app.auth import AuthConfig, hash_password
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection
from app.main import create_app
from app.storage_quota import QuotaUnavailable, StorageRuntime
from app.upload_reconciliation import combined_inventory
from app.video_evidence import VideoEvidenceError, process_attempt_video
from app.video_processing import VideoLimits


class LabeledSyntheticDetector:
    simulated = True

    def __init__(self, *, fail_on_index=None, empty=False):
        self.fail_on_index = fail_on_index
        self.empty = empty

    def detect(self, image):
        if self.fail_on_index is not None and image.metadata.index == self.fail_on_index:
            raise RuntimeError('injected detector failure')
        if self.empty:
            return []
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


def _setup_claimed_attempt(tmp_path, video_path, *, consent=True, max_storage=200_000):
    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    storage_root.mkdir(mode=0o700, exist_ok=True)
    store = BatchStore(db_path)
    store.initialize()
    runtime = StorageRuntime(
        storage_root, max_storage_bytes=max_storage, max_entries=100,
        max_upload_bytes=100_000, max_evidence_bytes=20_000,
    )
    with video_path.open('rb') as handle:
        video_key = runtime.upload.save(
            handle,
            lambda ref: _insert_report(store, 'r1', ref, consent=consent),
        )
    store.select('r1')
    store.start_batch('b1')
    prov = AttemptProvenance('r1', 'b1', 'a1', 'fixture', 'fixture-w', 'cfg-1', 'none', 'time-1.0s')
    store.claim_attempt(prov, 'worker-1')
    return store, runtime, video_key


def _insert_report(store, report_id, video_key, *, consent=True):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, video_storage_key, size_bytes, created_at) "
            "VALUES (?, 'Road A', '2026-11-30', '2026-11-30T00:00:00Z', ?, 100, '2026-11-30T00:00:00Z')",
            (report_id, video_key),
        )
        if consent:
            conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def test_integrated_happy_path_and_authorized_http_evidence(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('secret-pw'), secure_cookie=False, session_seconds=60)
    app = create_app(db_path, storage_root, auth_cfg, max_upload_bytes=100_000, max_storage_bytes=300_000)
    headers = {'X-Road-Location': 'Jalan Test', 'X-Observed-Date': '2026-11-30',
               'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    with TestClient(app) as client:
        uploaded = client.post('/reports', headers=headers, content=h264_video.read_bytes())
        assert uploaded.status_code == 201
        report_id = uploaded.json()['id']

        assert client.get(f'/admin/reports/{report_id}/results').status_code == 401
        login = client.post('/auth/login', json={'password': 'secret-pw'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        assert client.post(f'/admin/reports/{report_id}/select', headers=csrf).status_code == 200

        store = BatchStore(db_path)
        store.start_batch('b1')
        store.claim_attempt(
            AttemptProvenance(report_id, 'b1', 'a1', 'fixture', 'fixture-w', 'cfg-1', 'none', 'time-1.0s'),
            'worker-1',
        )
        result = process_attempt_video(
            store, app.state.storage_runtime, 'a1', 'worker-1',
            VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
            1.0, 10, LabeledSyntheticDetector(), 0.5,
        )
        assert result.complete is True
        assert [f.detections[0].frame.index for f in result.frames] == [0, 2]
        assert [f.detections[0].frame.timestamp_ms for f in result.frames] == [0.0, 1000.0]

        res_resp = client.get(f'/admin/reports/{report_id}/results')
        assert res_resp.status_code == 200
        body = res_resp.json()
        assert body['current_result']['attempt_id'] == 'a1'
        assert body['current_result']['coverage']['coverage_complete'] is True
        assert len(body['current_result']['detections']) == 2
        ref0 = body['current_result']['detections'][0]['evidence_ref']

        ev_resp = client.get(f'/admin/reports/{report_id}/evidence/{ref0}')
        assert ev_resp.status_code == 200
        assert ev_resp.headers['cache-control'] == 'private, no-store'
        assert ev_resp.headers['x-content-type-options'] == 'nosniff'
        assert ev_resp.content.startswith(b'P6\n32 24\n255\n')

        manifest = store.get_attempt_manifest('a1')
        (storage_root / 'bundles' / manifest['bundle_id'] / ref0).write_bytes(b'P6\n' + b'9' * 5000 + b' 1\n255\nabc')
        assert client.get(f'/admin/reports/{report_id}/evidence/{ref0}').status_code == 404
        integrity = client.get(f'/admin/reports/{report_id}/results').json()['current_result']
        assert integrity['verified'] is False
        assert integrity['evidence_integrity'] == 'corrupt_or_missing'
        scan = combined_inventory(storage_root, db_path, max_evidence_bytes=20_000)
        assert ref0 in scan['corrupt_evidence_references']

        # Unlinked valid-hex ref and traversal fail closed.
        assert client.get(f'/admin/reports/{report_id}/evidence/' + ('0' * 64)).status_code == 404
        assert client.get(f'/admin/reports/{report_id}/evidence/not-a-valid-ref').status_code == 404

        # Unauthenticated session fail-closed after logout.
        assert client.post('/auth/logout', headers=csrf).status_code == 204
        assert client.get(f'/admin/reports/{report_id}/evidence/{ref0}').status_code == 401


def test_precheck_rejects_stale_attempt_and_records_missing_consent_failure(tmp_path, h264_video):
    from app.worker import BatchWorker, ProcessingConfig

    store, runtime, _ = _setup_claimed_attempt(tmp_path, h264_video, consent=False)
    try:
        with pytest.raises(BatchConflict):
            process_attempt_video(
                store, runtime, 'a1', 'wrong-worker',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        # Stale check did not disturb the active attempt.
        assert store.batch_counts('b1')['processing'] == 1

        # Missing consent transitions the owned claimed attempt to 'failed' instead of leaking ValueError.
        with pytest.raises(VideoEvidenceError, match='consent|source'):
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert store.batch_counts('b1')['failed'] == 1
        assert store.get_report_results('r1')['current_result'] is None

        # A second report with valid source/consent in a batch continues safely after a missing-source item.
        with h264_video.open('rb') as handle:
            valid_key = runtime.upload.save(handle, lambda ref: _insert_report(store, 'r2', ref, consent=True))
        assert valid_key
        store.add_report('r_nosrc', road_location='No Src', observed_date='2026-11-30')
        with store.connect() as conn:
            conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', ('r_nosrc',))
        store.select('r_nosrc')
        store.select('r2')
        store.close_batch('b1')
        store.start_batch('b2')
        cfg = ProcessingConfig(
            limits=VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
            interval_seconds=1.0, max_source_frames=10, threshold=0.5,
            model_id='sim', weights_id='sim', config_id='cfg', dataset_id='none', sampling_policy='time-1.0s',
        )
        worker = BatchWorker(store, runtime, LabeledSyntheticDetector(), cfg, worker_id='w-batch')
        steps = worker.run_until_idle()
        assert [(s.report_id, s.status) for s in steps] == [
            ('r1', 'failed'), ('r2', 'succeeded'), ('r_nosrc', 'failed')
        ]
    finally:
        runtime.close()


def test_incomplete_coverage_fails_without_success_publication(tmp_path, h264_video):
    store, runtime, video_key = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        with pytest.raises(VideoEvidenceError, match='incomplete temporal coverage') as err:
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                0.1, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert err.value.coverage is not None
        assert err.value.coverage.missed_bins > 0
        assert len(err.value.partial_frames) > 0
        assert store.batch_counts('b1')['failed'] == 1
        report_res = store.get_report_results('r1')
        assert report_res['current_result'] is None
        assert report_res['attempts'][0]['status'] == 'failed'
        assert report_res['attempts'][0]['coverage']['coverage_complete'] is False
        assert len(report_res['attempts'][0]['evidence_frames']) == len(err.value.partial_frames)
        assert not store.is_evidence_authorized_for_report('r1', err.value.partial_frames[0].reference)
        # Source video and partial evidence are preserved (no automatic deletion).
        with runtime.upload.open(video_key) as src:
            assert len(src.read()) > 0
    finally:
        runtime.close()


def test_detector_failure_and_reconciliation_preserve_partial_evidence(tmp_path, h264_video):
    store, runtime, video_key = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        with pytest.raises(VideoEvidenceError) as err:
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(fail_on_index=2), 0.5,
            )
        assert len(err.value.partial_frames) == 1
        ref0 = err.value.partial_frames[0].reference
        manifest = store.get_attempt_manifest('a1')
        item = next(item for item in manifest['files'] if item['file_id'] == ref0)
        with BundleReader(tmp_path / 'private', manifest['bundle_id'], max_bytes=runtime.evidence.max_bytes) as reader:
            assert reader.read(ref0, byte_length=item['byte_length'], sha256=item['sha256']).startswith(b'P6\n32 24\n255\n')
        report_res = store.get_report_results('r1')
        assert report_res['current_result'] is None
        assert report_res['attempts'][0]['status'] == 'failed'
        assert [e['evidence_ref'] for e in report_res['attempts'][0]['evidence_frames']] == [ref0]

        inv = combined_inventory(tmp_path / 'private', tmp_path / 'db.sqlite')
        assert inv['unreferenced_final'] == []
        assert inv['missing_upload_references'] == []
        assert inv['missing_evidence_references'] == []
        # Source video remains untouched.
        assert (tmp_path / 'private' / video_key).is_file()
    finally:
        runtime.close()


def test_missing_evidence_before_publication_rejects_success(tmp_path, h264_video, monkeypatch):
    store, runtime, _ = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        monkeypatch.setattr(
            AttemptBundleWriter, 'read',
            lambda self, ref: (_ for _ in ()).throw(FileNotFoundError('missing evidence')),
        )
        with pytest.raises(VideoEvidenceError, match='evidence verification failed'):
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert store.get_report_results('r1')['current_result'] is None
        assert store.batch_counts('b1')['failed'] == 1
    finally:
        runtime.close()


def test_legacy_result_without_evidence_is_not_verified(tmp_path):
    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    app = create_app(db_path, root, AuthConfig(hash_password('secret-pw'), secure_cookie=False, session_seconds=60))
    with TestClient(app) as client:
        store = BatchStore(db_path)
        store.add_report('legacy')
        store.select('legacy')
        store.start_batch('b')
        store.claim_attempt(AttemptProvenance('legacy', 'b', 'a', 'm', 'w', 'c', 'd', 's'), 'worker')
        store.publish_attempt('a', 'worker', [])
        client.post('/auth/login', json={'password': 'secret-pw'},
                    headers={'X-Requested-With': 'XMLHttpRequest'})
        result = client.get('/admin/reports/legacy/results').json()['current_result']
        assert result['evidence_integrity'] == 'none'
        assert result['verified'] is False


def test_evidence_free_space_check_fails_before_file_write(tmp_path, h264_video, monkeypatch):
    store, runtime, _ = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        monkeypatch.setattr(
            'app.private_evidence.os.fstatvfs',
            lambda _fd: SimpleNamespace(f_bavail=0, f_frsize=4096),
        )
        with pytest.raises(VideoEvidenceError) as err:
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert isinstance(err.value.__cause__, QuotaUnavailable)
        assert err.value.partial_frames == ()
        assert store.batch_counts('b1')['failed'] == 1
    finally:
        runtime.close()


def test_zero_detection_video_publishes_succeeded_and_preserves_evidence(tmp_path, h264_video):
    store, runtime, _ = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        outcome = process_attempt_video(
            store, runtime, 'a1', 'worker-1',
            VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
            1.0, 10, LabeledSyntheticDetector(empty=True), 0.5,
        )
        assert outcome.complete is True
        assert len(outcome.frames) == 2
        res = store.get_report_results('r1')
        assert res['current_result']['attempt_id'] == 'a1'
        assert res['current_result']['detections'] == []
        assert len(res['current_result']['evidence_frames']) == 2
        ref0 = res['current_result']['evidence_frames'][0]['evidence_ref']
        assert store.is_evidence_authorized_for_report('r1', ref0) is True
    finally:
        runtime.close()


def test_corrupt_source_video_fails_safely_and_preserves_file(tmp_path, h264_video):
    store, runtime, video_key = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        # Replace stored bytes cleanly to simulate corrupt content at decode time.
        target = tmp_path / 'private' / video_key
        os.chmod(target, 0o600)
        target.write_bytes(b'corrupt-not-mp4')
        with pytest.raises(VideoEvidenceError):
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert store.batch_counts('b1')['failed'] == 1
        assert target.is_file()
    finally:
        runtime.close()


def test_stale_result_evidence_blocked_and_shared_upload_evidence_quota(tmp_path, h264_video):
    import io
    import threading
    from concurrent.futures import ThreadPoolExecutor

    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('secret-pw'), secure_cookie=False)
    app = create_app(db_path, storage_root, auth_cfg, max_upload_bytes=20_000, max_storage_bytes=60_000)

    with TestClient(app) as client:
        login = client.post('/auth/login', json={'password': 'secret-pw'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        headers = {'X-Road-Location': 'Jalan Test', 'X-Observed-Date': '2026-11-30',
                   'X-Consent': 'true', 'Content-Type': 'video/mp4'}
        report_id = client.post('/reports', headers=headers, content=h264_video.read_bytes()).json()['id']
        client.post(f'/admin/reports/{report_id}/select', headers=csrf)

        store = BatchStore(db_path)
        store.start_batch('b1')
        store.claim_attempt(
            AttemptProvenance(report_id, 'b1', 'a1', 'fixture', 'fixture-w', 'cfg-1', 'none', 'time-1.0s'),
            'w1',
        )
        with pytest.raises(VideoEvidenceError):
            process_attempt_video(
                store, app.state.storage_runtime, 'a1', 'w1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
                1.0, 10, LabeledSyntheticDetector(fail_on_index=2), 0.5,
            )
        old_ref = store.get_report_results(report_id)['attempts'][0]['evidence_frames'][0]['evidence_ref']

        # Retry succeeds as a2 and sets current_results.
        store.retry_attempt('a1')
        store.claim_attempt(
            AttemptProvenance(report_id, 'b1', 'a2', 'fixture', 'fixture-w', 'cfg-1', 'none', 'time-1.0s'),
            'w1',
        )
        res2 = process_attempt_video(
            store, app.state.storage_runtime, 'a2', 'w1',
            VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
            1.0, 10, LabeledSyntheticDetector(), 0.5,
        )
        new_ref = res2.frames[0].reference

        # Report-level evidence endpoint serves only current attempt's evidence, not stale a1.
        assert client.get(f'/admin/reports/{report_id}/evidence/{new_ref}').status_code == 200
        assert client.get(f'/admin/reports/{report_id}/evidence/{old_ref}').status_code == 404
        # Attempt-scoped endpoint still inspects historical attempt a1 with admin auth.
        assert client.get(f'/admin/attempts/a1/evidence/{old_ref}').status_code == 200

        # Combined upload + evidence reservation shares one QuotaCoordinator.
        runtime = app.state.storage_runtime
        entered, release = threading.Event(), threading.Event()

        class BlockingStream(io.BytesIO):
            def read(self, size=-1):
                entered.set()
                assert release.wait(5)
                return super().read(size)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(runtime.upload.save, BlockingStream(h264_video.read_bytes()), lambda _: None)
            assert entered.wait(5)
            try:
                with pytest.raises(QuotaUnavailable):
                    runtime.evidence.save(b'y' * 50_000)
            finally:
                release.set()
            fut.result(timeout=5)


def test_evidence_verify_rejects_tampered_mode_and_hardlink(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with StorageRuntime(root, max_storage_bytes=10_000, max_entries=20,
                        max_upload_bytes=5_000, max_evidence_bytes=1_000) as runtime:
        ref = runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
        assert runtime.evidence.verify(ref) > 0
        os.chmod(root / ref, 0o644)
        with pytest.raises(ValueError):
            runtime.evidence.verify(ref)
        os.chmod(root / ref, 0o600)
        os.link(root / ref, root / 'alias')
        with pytest.raises(ValueError):
            runtime.evidence.verify(ref)
        os.unlink(root / 'alias')
        assert runtime.evidence.verify(ref) > 0


def test_publish_verified_attempt_enforces_coverage_evidence_and_zero_detections(tmp_path):
    from app.contracts import Frame
    from app.video_processing import TimeSamplingReport

    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()
    store.add_report('r1')
    store.select('r1')
    store.start_batch('b1')
    store.claim_attempt(
        AttemptProvenance('r1', 'b1', 'a1', 'sim', 'sim', 'cfg', 'none', 'time-1.0s'),
        'w1',
    )

    good_cov = TimeSamplingReport(4, 2, 0, 1500.0, 1000.0, 2.0, 0.5, 1.0)
    bad_cov = TimeSamplingReport(4, 2, 1, 1500.0, 1000.0, 2.0, 0.5, 1.0)
    ppm = b'P6\n2 2\n255\n' + (b'\x00' * 12)

    with StorageRuntime(root, max_storage_bytes=10_000, max_entries=20,
                        max_upload_bytes=5_000, max_evidence_bytes=1_000) as runtime:
        ref0 = runtime.evidence.save(ppm)
        ref1 = runtime.evidence.save(ppm)
        frames = [(0, 0.0, ref0), (2, 1000.0, ref1)]
        det = Detection(Frame(2, 2, 0, 0.0), 'pothole', 0.9, (0, 0, 1, 1))

        # Missing coverage rejected.
        with pytest.raises(ValueError):
            store.publish_verified_attempt(
                'a1', 'w1', [('d0', det, ref0)],
                coverage=None, frame_evidence=frames, evidence_store=runtime.evidence,
            )
        # Incomplete coverage rejected.
        with pytest.raises(ValueError):
            store.publish_verified_attempt(
                'a1', 'w1', [('d0', det, ref0)],
                coverage=bad_cov, frame_evidence=frames, evidence_store=runtime.evidence,
            )
        # Mismatched frame evidence count vs coverage.samples rejected.
        with pytest.raises(ValueError):
            store.publish_verified_attempt(
                'a1', 'w1', [('d0', det, ref0)],
                coverage=good_cov, frame_evidence=[(0, 0.0, ref0)], evidence_store=runtime.evidence,
            )
        # Detection referencing wrong evidence_ref vs frame_evidence rejected.
        with pytest.raises(ValueError):
            store.publish_verified_attempt(
                'a1', 'w1', [('d0', det, ref1)],
                coverage=good_cov, frame_evidence=frames, evidence_store=runtime.evidence,
            )
        # Missing / tampered evidence file on disk rejected before DB commit.
        os.chmod(root / ref1, 0o644)
        with pytest.raises(ValueError):
            store.publish_verified_attempt(
                'a1', 'w1', [('d0', det, ref0)],
                coverage=good_cov, frame_evidence=frames, evidence_store=runtime.evidence,
            )
        os.chmod(root / ref1, 0o600)
        (root / ref1).write_bytes(b'P6\n2 2\n255\n' + b'x' * 11)
        with pytest.raises(ValueError, match='evidence verification failed'):
            store.publish_verified_attempt(
                'a1', 'w1', [], coverage=good_cov,
                frame_evidence=frames, evidence_store=runtime.evidence,
            )
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts').fetchone() == ('processing',)
            assert conn.execute('SELECT count(*) FROM current_results').fetchone() == (0,)
        (root / ref1).write_bytes(ppm)
        # Stale/wrong worker rejected.
        with pytest.raises(BatchConflict):
            store.publish_verified_attempt(
                'a1', 'wrong', [('d0', det, ref0)],
                coverage=good_cov, frame_evidence=frames, evidence_store=runtime.evidence,
            )
        # Valid zero-detection publication succeeds with complete coverage and verified evidence.
        store.publish_verified_attempt(
            'a1', 'w1', [],
            coverage=good_cov, frame_evidence=frames, evidence_store=runtime.evidence,
        )
        res = store.get_report_results('r1')
        assert res['current_result']['attempt_id'] == 'a1'
        assert res['current_result']['detections'] == []
        assert len(res['current_result']['evidence_frames']) == 2


def test_attempt_decode_timeout_kills_subprocess_and_marks_failed(tmp_path, h264_video, monkeypatch):
    import subprocess as sp
    import app.video_processing as vp

    store, runtime, video_key = _setup_claimed_attempt(tmp_path, h264_video)
    try:
        real_popen = sp.Popen
        children = []

        def hanging_decode(args, **kwargs):
            if args and 'ffmpeg' in str(args[0]):
                proc = real_popen(['python3', '-c', 'import time; time.sleep(30)'], **kwargs)
                children.append(proc)
                return proc
            return real_popen(args, **kwargs)

        monkeypatch.setattr(vp.subprocess, 'Popen', hanging_decode)
        with pytest.raises(VideoEvidenceError):
            process_attempt_video(
                store, runtime, 'a1', 'worker-1',
                VideoLimits(100_000, 10, 64, 64, 10, 1, 3.0),
                1.0, 10, LabeledSyntheticDetector(), 0.5,
            )
        assert len(children) == 1
        assert children[0].returncode is not None
        assert store.batch_counts('b1')['failed'] == 1
        assert store.get_report_results('r1')['current_result'] is None
        assert (tmp_path / 'private' / video_key).is_file()
    finally:
        runtime.close()
