import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient
from dataclasses import replace

from app.auth import AuthConfig, hash_password
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection
from app.storage_quota import QuotaUnavailable, StorageRuntime
from app.main import create_app
from app.video_processing import VideoLimits
from app.worker import BatchWorker, ProcessingConfig


@pytest.mark.parametrize('status', ['conflict', 'error'])
def test_background_retries_returned_failure(tmp_path, monkeypatch, status):
    from app.worker import WorkerStepResult
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        calls, done = [], threading.Event()
        def run():
            calls.append(1)
            if len(calls) == 1:
                return [WorkerStepResult(attempt_id='a', batch_id='b', report_id='r', status=status)]
            done.set()
            return []
        monkeypatch.setattr(worker, 'run_until_idle', run)
        worker.start_background()
        worker.wake()
        try:
            assert done.wait(2)
        finally:
            worker.stop(timeout=2)


def test_reconciled_legacy_claim_with_history_is_claimable(tmp_path, h264_video):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        assert worker.run_once().status == 'succeeded'
        with store.connect() as conn:
            conn.execute("UPDATE batch_items SET status='processing', worker='legacy' WHERE batch_id='b1' AND report_id='r1'")
        store.reconcile_interrupted(force_startup=True)
        assert store.batch_counts('b1')['queued'] == 1
        result = worker.run_once()
        assert result is not None and result.status == 'succeeded'


def test_unexpected_error_after_renewal_failure_does_not_persist(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config(),
                             worker_id='w1', clock=lambda: 1000.0)
        calls = []
        original_fail = store.fail_attempt_with_evidence

        def fail(*args, **kwargs):
            calls.append(args)
            return original_fail(*args, **kwargs)

        def process(*args, **kwargs):
            with store.connect() as conn:
                assert conn.execute("SELECT lease_expires_at > '1970-01-01T00:16:40' FROM worker_leases").fetchone()[0] == 1
            with pytest.raises(BatchConflict, match='worker lease renewal failed'):
                kwargs['on_frame']()
            assert kwargs['lease_lost']()
            raise RuntimeError('unexpected processing failure')

        def renew(*args, **kwargs):
            raise OSError('transient renewal failure')

        monkeypatch.setattr(store, 'renew_worker_lease', renew)
        monkeypatch.setattr(store, 'fail_attempt_with_evidence', fail)
        monkeypatch.setattr('app.worker.process_attempt_video', process)
        result = worker.run_once()
        assert calls == []
        assert result.status == 'conflict'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (result.attempt_id,)).fetchone()[0] == 'processing'


def test_inflight_heartbeat_failure_fences_unexpected_processing_error(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    renewal_entered = threading.Event()
    release_renewal = threading.Event()
    joining_heartbeat = threading.Event()
    results, errors, failures, publications = [], [], [], []
    original_join = threading.Thread.join

    def observed_join(thread, *args, **kwargs):
        if thread.name == 'race-worker-hb':
            joining_heartbeat.set()
        return original_join(thread, *args, **kwargs)

    def renew(*args, **kwargs):
        renewal_entered.set()
        if not release_renewal.wait(5):
            raise AssertionError('heartbeat renewal was not released')
        raise OSError('renewal failed')

    def process(*args, **kwargs):
        if not renewal_entered.wait(5):
            raise AssertionError('heartbeat renewal did not start')
        raise RuntimeError('unexpected processing failure')

    monkeypatch.setattr(threading.Thread, 'join', observed_join)
    monkeypatch.setattr(store, 'renew_worker_lease', renew)
    monkeypatch.setattr(store, 'fail_attempt_with_evidence', lambda *a, **kw: failures.append((a, kw)))
    monkeypatch.setattr(store, 'publish_verified_attempt', lambda *a, **kw: publications.append((a, kw)))
    monkeypatch.setattr('app.worker.process_attempt_video', process)
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(),
                             replace(_make_config(), lease_ttl_seconds=0.12),
                             worker_id='race-worker', clock=lambda: 1000.0)

        def run():
            try:
                results.append(worker.run_once())
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=run, name='race-test-worker')
        thread.start()
        try:
            assert renewal_entered.wait(3), 'heartbeat did not enter renewal'
            assert joining_heartbeat.wait(3), 'failure handling did not join heartbeat'
            assert not failures
            assert not publications
        finally:
            release_renewal.set()
            thread.join(5)
        assert not thread.is_alive()
        assert not errors
        assert len(results) == 1
        assert results[0].status == 'conflict'
        assert results[0].error == 'worker lease renewal failed'
        assert not failures
        assert not publications
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?',
                                (results[0].attempt_id,)).fetchone()[0] == 'processing'


def test_shutdown_immediately_after_sampling_interrupts_owned_attempt(tmp_path, h264_video, monkeypatch):
    from app.video_processing import TimeSamplingReport
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        def sample(*args, **kwargs):
            worker._stop = True
            return TimeSamplingReport(1, 1, 0, 0, 0, 1, 0, 1)
        monkeypatch.setattr('app.video_evidence.sample_video_time_fd', sample)
        result = worker.run_once()
        assert result.status == 'interrupted'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (result.attempt_id,)).fetchone()[0] == 'interrupted'
            assert conn.execute('SELECT count(*) FROM worker_leases').fetchone()[0] == 0


def test_shutdown_while_before_publish_waits_interrupts(tmp_path, h264_video, monkeypatch):
    from app.video_processing import TimeSamplingReport
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    entered, release = threading.Event(), threading.Event()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        original_renew = store.renew_worker_lease
        def blocked_renew(*args, **kwargs):
            entered.set()
            assert release.wait(3)
            return original_renew(*args, **kwargs)
        monkeypatch.setattr(store, 'renew_worker_lease', blocked_renew)
        monkeypatch.setattr('app.video_evidence.sample_video_time_fd',
                            lambda *a, **kw: TimeSamplingReport(1, 1, 0, 0, 0, 1, 0, 1))
        published = []
        monkeypatch.setattr(store, 'publish_verified_attempt', lambda *a, **kw: published.append(1))
        results = []
        thread = threading.Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        try:
            assert entered.wait(2)
            worker.stop(timeout=0.1)
        finally:
            release.set()
            thread.join(3)
        assert not thread.is_alive()
        assert not published
        assert results[0].status == 'interrupted'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (results[0].attempt_id,)).fetchone()[0] == 'interrupted'


def test_lease_loss_before_publication_fences_success(tmp_path, h264_video, monkeypatch):
    from app.video_processing import TimeSamplingReport
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    entered, failed, release = threading.Event(), threading.Event(), threading.Event()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), replace(_make_config(), lease_ttl_seconds=0.12))
        def renew(*args, **kwargs):
            failed.set()
            raise OSError('transient renewal failure')
        def sample(*args, **kwargs):
            entered.set()
            assert release.wait(3)
            return TimeSamplingReport(1, 1, 0, 0, 0, 1, 0, 1)
        published = []
        monkeypatch.setattr(store, 'renew_worker_lease', renew)
        monkeypatch.setattr('app.video_evidence.sample_video_time_fd', sample)
        monkeypatch.setattr(store, 'publish_verified_attempt', lambda *a, **kw: published.append(1))
        results = []
        thread = threading.Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        try:
            assert entered.wait(2) and failed.wait(2)
        finally:
            release.set()
            thread.join(3)
        assert not thread.is_alive()
        assert not published
        assert results[0].status == 'conflict'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (results[0].attempt_id,)).fetchone()[0] == 'processing'


def test_background_retry_without_second_wake(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        done = threading.Event()
        calls = []
        def run():
            calls.append(1)
            if len(calls) == 1:
                raise OSError('temporary')
            done.set()
        monkeypatch.setattr(worker, 'run_until_idle', run)
        worker.start_background()
        worker.wake()
        try:
            assert done.wait(2)
            assert len(calls) == 2
        finally:
            worker.stop(timeout=2)


def test_retry_budget_and_explicit_wake(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        fourth = threading.Event()
        recovered = threading.Event()
        calls = []
        def run():
            calls.append(time.monotonic())
            if len(calls) <= 4:
                if len(calls) == 4:
                    fourth.set()
                raise OSError('temporary')
            recovered.set()
        monkeypatch.setattr(worker, 'run_until_idle', run)
        worker.start_background()
        worker.wake()
        try:
            assert fourth.wait(3)
            assert not recovered.wait(0.2)
            assert len(calls) == 4
            assert calls[3] - calls[0] >= 0.6
            assert worker.status()['last_error']['retry_exhausted']
            worker.wake()
            assert recovered.wait(2)
        finally:
            assert worker.stop(timeout=2)


def test_stop_interrupts_retry_wait(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        failed = threading.Event()
        def run():
            failed.set()
            raise OSError('temporary')
        monkeypatch.setattr(worker, 'run_until_idle', run)
        worker.start_background()
        worker.wake()
        assert failed.wait(2)
        assert worker.stop(timeout=0.5)


def test_shutdown_waits_for_blocked_work_and_runs_callback_once(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def run():
            entered.set()
            assert release.wait(3)
            calls.append('work')
        def callback():
            calls.append('close')
            closed.set()
        monkeypatch.setattr(worker, 'run_until_idle', run)
        worker.start_background()
        worker.wake()
        assert entered.wait(2)
        assert not worker.stop(timeout=0.01)
        worker.set_on_stopped(callback)
        assert not closed.is_set()
        release.set()
        assert closed.wait(2)
        assert worker.stop(timeout=2)
        assert calls == ['work', 'close']


@pytest.mark.parametrize('register_before_exit', [True, False])
def test_shutdown_registration_at_finalization_closes_after_last_runtime_use(
        tmp_path, monkeypatch, register_before_exit):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    runtime = StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                             max_upload_bytes=100_000, max_evidence_bytes=20_000)
    worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def run():
        entered.set()
        assert release.wait(3)
        runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
        calls.append('last-use')
    def close():
        calls.append('close')
        runtime.close()
        closed.set()
    monkeypatch.setattr(worker, 'run_until_idle', run)
    worker.start_background()
    worker.wake()
    try:
        assert entered.wait(2)
        assert not worker.stop(timeout=0.01)
        if register_before_exit:
            worker.set_on_stopped(close)
        release.set()
        if not register_before_exit:
            assert worker.stop(timeout=2)
            worker.set_on_stopped(close)
        assert closed.wait(2)
        assert calls == ['last-use', 'close']
    finally:
        release.set()
        worker.stop(timeout=3)
        if not closed.is_set():
            runtime.close()


def test_takeover_fences_late_callback_and_preserves_new_attempt(tmp_path, h264_video, monkeypatch):
    from app.video_processing import TimeSamplingReport

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    entered, release, renewed = threading.Event(), threading.Event(), threading.Event()
    clock = [1000.0]
    results = []
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(),
                             replace(_make_config(), lease_ttl_seconds=0.12),
                             worker_id='old', clock=lambda: clock[0])
        old_renew = store.renew_worker_lease
        def renew(*args, **kwargs):
            try:
                return old_renew(*args, **kwargs)
            finally:
                if clock[0] > 1000:
                    renewed.set()
        def processing(*args, should_cancel, on_frame, **kwargs):
            entered.set()
            assert release.wait(3)
            assert should_cancel()
            on_frame()
        monkeypatch.setattr(store, 'renew_worker_lease', renew)
        monkeypatch.setattr('app.worker.process_attempt_video', processing)
        thread = threading.Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        try:
            assert entered.wait(2)
            with store.connect() as conn:
                old_id, old_token = conn.execute('SELECT attempt_id, lease_token FROM worker_leases').fetchone()
            clock[0] = 1010.0
            store.reconcile_interrupted(now=clock[0])
            store.retry_attempt(old_id)
            store.acquire_worker_lease('new', 'new-token', ttl_seconds=30, now=clock[0])
            prov = AttemptProvenance('r1', 'b1', 'new-attempt', 'm', 'w', 'c', 'd', 'policy')
            store.claim_next_attempt('b1', 'new', 'new-token', lambda _b, _r: prov,
                                     ttl_seconds=30, now=clock[0])
            assert renewed.wait(2)
            ref = runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
            coverage = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)
            with pytest.raises(BatchConflict):
                store.publish_verified_attempt(old_id, 'old', [], coverage=coverage,
                    frame_evidence=[(0, 0.0, ref)], evidence_store=runtime.evidence,
                    lease_token=old_token, now=clock[0])
        finally:
            release.set()
            thread.join(3)
        assert not thread.is_alive()
        assert results[0].status == 'conflict'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (old_id,)).fetchone()[0] == 'interrupted'
            assert conn.execute('SELECT status FROM attempts WHERE id=?', ('new-attempt',)).fetchone()[0] == 'processing'
            assert tuple(conn.execute('SELECT worker, lease_token, attempt_id FROM worker_leases').fetchone()) == ('new', 'new-token', 'new-attempt')


def test_heartbeat_failure_signals_blocked_attempt(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    entered, release, renewal_failed = threading.Event(), threading.Event(), threading.Event()
    observed = []
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(),
                             replace(_make_config(), lease_ttl_seconds=0.12))
        def renew(*args, **kwargs):
            renewal_failed.set()
            raise OSError('unavailable')
        def processing(*args, should_cancel, **kwargs):
            entered.set()
            assert release.wait(3)
            observed.append(should_cancel())
            raise BatchConflict('lease lost')
        monkeypatch.setattr(store, 'renew_worker_lease', renew)
        monkeypatch.setattr('app.worker.process_attempt_video', processing)
        results = []
        thread = threading.Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        try:
            assert entered.wait(2)
            assert renewal_failed.wait(2)
        finally:
            release.set()
            thread.join(3)
        assert not thread.is_alive()
        assert observed == [True]
        assert results[0].status == 'conflict'
        assert worker.status()['last_error']['error'] == 'worker lease renewal failed'


class LabeledFixtureDetector:
    simulated = True

    def __init__(self, *, fail_report_markers=()):
        self.fail_markers = set(fail_report_markers)
        self.calls = []

    def detect(self, image):
        self.calls.append((image.metadata.index, image.metadata.timestamp_ms))
        return [Detection(image.metadata, 'pothole', 0.9, (1, 1, 8, 8))]


@pytest.fixture
def h264_video(tmp_path):
    path = tmp_path / 'clip.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
         'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
         '-threads', '1', '-pix_fmt', 'yuv420p', str(path)],
        check=True, timeout=15,
    )
    return path


def _make_config(*, interval=1.0, auto_close=True):
    return ProcessingConfig(
        limits=VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
        interval_seconds=interval,
        max_source_frames=10,
        threshold=0.5,
        model_id='fixture-detector',
        weights_id='fixture-v1',
        config_id='cfg-1',
        dataset_id='synthetic',
        sampling_policy=f'time-{interval}s',
        lease_ttl_seconds=30.0,
        auto_close_all_succeeded=auto_close,
    )


def _upload_and_select(store, runtime, video_path, report_id):
    with video_path.open('rb') as handle:
        key = runtime.upload.save(
            handle,
            lambda ref: _insert_report(store, report_id, ref),
        )
    store.select(report_id)
    return key


def _insert_report(store, report_id, ref):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, video_storage_key, size_bytes, created_at) "
            "VALUES (?, 'Road B', '2026-11-30', '2026-11-30T00:00:00Z', ?, 100, '2026-11-30T00:00:00Z')",
            (report_id, ref),
        )
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def test_worker_isolates_failure_preserves_history_and_retries(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()

    class FlakyOnSecondVideo:
        simulated = True

        def __init__(self):
            self.video_calls = 0
            self.fail_once = True

        def detect(self, image):
            if image.metadata.index == 0:
                self.video_calls += 1
            if self.fail_once and self.video_calls == 2 and image.metadata.index == 2:
                self.fail_once = False
                raise RuntimeError('transient failure on second video')
            return [Detection(image.metadata, 'pothole', 0.8, (1, 1, 8, 8))]

    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        key1 = _upload_and_select(store, runtime, h264_video, 'r1')
        key2 = _upload_and_select(store, runtime, h264_video, 'r2')
        store.start_batch('b1')
        # Upload and select r3 after snapshot: must not join b1.
        _upload_and_select(store, runtime, h264_video, 'r3')
        assert store.members('b1') == ['r1', 'r2']

        worker = BatchWorker(store, runtime, FlakyOnSecondVideo(), _make_config(), worker_id='w1')
        results = worker.run_until_idle()
        assert [(r.report_id, r.status) for r in results] == [('r1', 'succeeded'), ('r2', 'failed')]
        # Batch remains active so r2 can be retried; r1 was not re-run.
        assert store.active_batch_id() == 'b1'
        assert store.batch_counts('b1') == {
            'queued': 0, 'processing': 0, 'succeeded': 1, 'failed': 1, 'interrupted': 0
        }
        assert worker.run_once() is None

        failed_attempt = store.get_report_results('r2')['attempts'][0]
        assert failed_attempt['status'] == 'failed'
        assert len(failed_attempt['evidence_frames']) == 1

        store.retry_attempt(failed_attempt['attempt_id'])
        retry_results = worker.run_until_idle()
        assert [(r.report_id, r.status) for r in retry_results] == [('r2', 'succeeded')]
        assert store.active_batch_id() is None  # auto-closed once all succeeded

        r2_res = store.get_report_results('r2')
        assert [a['status'] for a in r2_res['attempts']] == ['failed', 'succeeded']
        assert r2_res['current_result']['attempt_id'] == r2_res['attempts'][1]['attempt_id']
        # Original uploaded videos preserved without automatic deletion.
        assert (root / key1).is_file() and (root / key2).is_file()


def test_startup_recovery_classifies_abandoned_work_without_auto_retry_or_deletion(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()
    clock = [1000.0]

    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        key1 = _upload_and_select(store, runtime, h264_video, 'r1')
        _upload_and_select(store, runtime, h264_video, 'r2')
        store.start_batch('b1')

        # Simulate a crashed worker leaving r1 in processing with an active lease and partial evidence.
        store.acquire_worker_lease('crashed-w', 'tok-old', ttl_seconds=30.0, now=clock[0])
        prov = AttemptProvenance('r1', 'b1', 'a-crashed', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'crashed-w', 'tok-old', lambda _b, _r: prov, ttl_seconds=30.0, now=clock[0])
        ev_ref = runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
        with store.connect() as conn:
            conn.execute('INSERT INTO attempt_evidence VALUES (?, 0, 0.0, ?)', ('a-crashed', ev_ref))

        # Active unexpired lease cannot be stolen by non-startup reconcile.
        with pytest.raises(BatchConflict, match='active'):
            store.reconcile_interrupted(force_startup=False, now=clock[0] + 5.0)

        # Startup recovery on restart classifies abandoned attempt as interrupted, frees item, does not auto-retry.
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config(),
                             worker_id='recovered-w', clock=lambda: clock[0] + 5.0)
        recovered = worker.recover_on_startup(force_startup=True)
        assert recovered['interrupted_attempts'] == ['a-crashed']

        # Stale worker output after recovery is rejected cleanly.
        with pytest.raises(BatchConflict):
            store.publish_attempt('a-crashed', 'crashed-w', [])

        # Worker processes r2 (queued), leaves interrupted r1 for explicit retry.
        steps = worker.run_until_idle()
        assert [(s.report_id, s.status) for s in steps] == [('r2', 'succeeded')]
        assert store.batch_counts('b1') == {
            'queued': 0, 'processing': 0, 'succeeded': 1, 'failed': 0, 'interrupted': 1
        }
        # Partial evidence and video preserved.
        assert runtime.evidence.read(ev_ref).startswith(b'P6')
        assert (root / key1).is_file()

        # Explicit retry now succeeds.
        store.retry_attempt('a-crashed')
        retry_steps = worker.run_until_idle()
        assert [(s.report_id, s.status) for s in retry_steps] == [('r1', 'succeeded')]
        assert [a['status'] for a in store.get_report_results('r1')['attempts']] == ['interrupted', 'succeeded']


def test_lease_conflict_blocks_concurrent_worker(tmp_path):
    db_path = tmp_path / 'db.sqlite'
    store = BatchStore(db_path)
    store.initialize()
    store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=30.0, now=100.0)
    with pytest.raises(BatchConflict, match='active worker lease'):
        store.acquire_worker_lease('w2', 'tok-2', ttl_seconds=30.0, now=110.0)
    # After expiry, new worker can acquire lease.
    store.acquire_worker_lease('w2', 'tok-2', ttl_seconds=30.0, now=131.0)


def test_http_end_to_end_batch_start_retry_close_and_concurrent_upload(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('admin-pass'), secure_cookie=False)
    detector = LabeledFixtureDetector()
    app = create_app(
        db_path, storage_root, auth_cfg,
        max_upload_bytes=100_000, max_storage_bytes=1_000_000,
        detector_adapter=detector, processing_config=_make_config(auto_close=False),
    )
    upload_headers = {'X-Road-Location': 'Jalan C', 'X-Observed-Date': '2026-11-30',
                      'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    with TestClient(app) as client:
        r1 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        assert client.post('/admin/batches/start').status_code == 401
        login = client.post('/auth/login', json={'password': 'admin-pass'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        assert client.post('/admin/batches/start', headers=csrf).status_code == 422  # none selected yet
        assert client.post(f'/admin/reports/{r1}/select', headers=csrf).status_code == 200

        started = client.post('/admin/batches/start', headers=csrf)
        assert started.status_code == 201
        batch_id = started.json()['batch_id']
        # Double start rejected while active.
        assert client.post('/admin/batches/start', headers=csrf).status_code == 409

        # Concurrent upload while batch is active/running stays excluded from snapshot.
        r2 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        assert client.post(f'/admin/reports/{r2}/select', headers=csrf).status_code == 200

        deadline = time.monotonic() + 10.0
        status = None
        while time.monotonic() < deadline:
            status = client.get(f'/admin/batches/{batch_id}').json()
            if status['counts']['succeeded'] == 1:
                break
            time.sleep(0.05)
        assert status['counts'] == {'queued': 0, 'processing': 0, 'succeeded': 1, 'failed': 0, 'interrupted': 0}
        assert [item['report_id'] for item in status['items']] == [r1]

        res1 = client.get(f'/admin/reports/{r1}/results').json()
        assert res1['current_result'] is not None
        assert len(res1['current_result']['detections']) == 2
        ev_ref = res1['current_result']['detections'][0]['evidence_ref']
        assert client.get(f'/admin/reports/{r1}/evidence/{ev_ref}').status_code == 200

        assert client.post(f'/admin/batches/{batch_id}/close', headers=csrf).status_code == 200
        assert client.get(f'/admin/batches/{batch_id}').json()['active'] is False


def test_concurrent_http_batch_starts_allow_only_one_and_second_process_locked(tmp_path, h264_video):
    import subprocess as sp
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('admin-pass'), secure_cookie=False)
    app = create_app(
        db_path, storage_root, auth_cfg,
        max_upload_bytes=100_000, max_storage_bytes=1_000_000,
        detector_adapter=LabeledFixtureDetector(), processing_config=_make_config(auto_close=False),
    )
    upload_headers = {'X-Road-Location': 'Jalan D', 'X-Observed-Date': '2026-11-30',
                      'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    with TestClient(app) as client:
        r1 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        login = client.post('/auth/login', json={'password': 'admin-pass'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        client.post(f'/admin/reports/{r1}/select', headers=csrf)

        # Unsupported second worker OS process is blocked by StorageRuntime exclusive lock.
        code = (
            "import sys\n"
            "from app.storage_quota import QuotaUnavailable, StorageRuntime\n"
            "try:\n"
            "    StorageRuntime(sys.argv[1], max_storage_bytes=100000, max_entries=10, max_upload_bytes=10000, max_evidence_bytes=10000)\n"
            "except QuotaUnavailable:\n"
            "    sys.exit(42)\n"
        )
        proc = sp.run([sys.executable, '-c', code, str(storage_root)], check=False)
        assert proc.returncode == 42

        barrier = Barrier(2)

        def start():
            barrier.wait()
            return client.post('/admin/batches/start', headers=csrf).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(lambda _: start(), range(2)))
        assert statuses == [201, 409]


def test_http_restart_recovery_and_retry_across_app_lifespans(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    storage_root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('admin-pass'), secure_cookie=False)
    upload_headers = {'X-Road-Location': 'Jalan E', 'X-Observed-Date': '2026-11-30',
                      'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    # First lifespan: upload, select, start batch manually in DB simulating abrupt crash mid-processing.
    app1 = create_app(db_path, storage_root, auth_cfg, max_upload_bytes=100_000, max_storage_bytes=1_000_000)
    with TestClient(app1) as client1:
        r1 = client1.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        login = client1.post('/auth/login', json={'password': 'admin-pass'},
                             headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        client1.post(f'/admin/reports/{r1}/select', headers=csrf)

        store = BatchStore(db_path)
        store.start_batch('b-crash')
        store.acquire_worker_lease('dead-w', 'dead-tok', ttl_seconds=30.0)
        store.claim_next_attempt(
            'b-crash', 'dead-w', 'dead-tok',
            lambda b, r: AttemptProvenance(r, b, 'a-crash', 'm', 'w', 'c', 'd', 'time-1.0s'),
        )

    # Second lifespan: BatchWorker starts, recovers abandoned attempt as interrupted, awaits explicit retry.
    app2 = create_app(
        db_path, storage_root, auth_cfg,
        max_upload_bytes=100_000, max_storage_bytes=1_000_000,
        detector_adapter=LabeledFixtureDetector(), processing_config=_make_config(auto_close=True),
    )
    with TestClient(app2) as client2:
        login = client2.post('/auth/login', json={'password': 'admin-pass'},
                             headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        status = client2.get('/admin/batches/b-crash').json()
        assert status['counts']['interrupted'] == 1

        # Explicit retry via HTTP completes the interrupted item and auto-closes batch.
        assert client2.post('/admin/attempts/a-crash/retry', headers=csrf).status_code == 200
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            status = client2.get('/admin/batches/b-crash').json()
            if status['counts']['succeeded'] == 1 and not status['active']:
                break
            time.sleep(0.05)
        assert status['counts']['succeeded'] == 1
        assert status['active'] is False
        attempts = client2.get(f'/admin/reports/{r1}/results').json()['attempts']
        assert [a['status'] for a in attempts] == ['interrupted', 'succeeded']


def test_worker_isolates_unexpected_exception_and_surfaces_persistence_failure(tmp_path, h264_video, monkeypatch):
    import sqlite3

    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()

    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        _upload_and_select(store, runtime, h264_video, 'r2')
        store.start_batch('b1')

        import app.worker as worker_mod
        original = worker_mod.process_attempt_video
        calls = []

        def explode_first(st, rt, attempt_id, *args, **kwargs):
            calls.append(attempt_id)
            if len(calls) == 1:
                raise RuntimeError('unexpected /private/secret/path failure')
            return original(st, rt, attempt_id, *args, **kwargs)

        monkeypatch.setattr(worker_mod, 'process_attempt_video', explode_first)
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config(), worker_id='w-iso')
        steps = worker.run_until_idle()
        assert [(s.report_id, s.status) for s in steps] == [('r1', 'failed'), ('r2', 'succeeded')]
        r1_att = store.get_report_results('r1')['attempts'][0]
        assert r1_att['status'] == 'failed'
        assert '/private/secret/path' not in r1_att['error']

        # When recording the failure itself fails in SQLite, error is surfaced, never reported succeeded.
        store.retry_attempt(r1_att['attempt_id'])

        def explode_always(*args, **kwargs):
            raise RuntimeError('unexpected crash')

        def fail_persist(*args, **kwargs):
            raise sqlite3.OperationalError('db locked')

        monkeypatch.setattr(worker_mod, 'process_attempt_video', explode_always)
        monkeypatch.setattr(store, 'fail_attempt_with_evidence', fail_persist)
        step = worker.run_once()
        assert step is not None
        assert step.status == 'error'
        assert 'db' in step.error or 'persistence' in step.error


def test_lease_expiry_blocks_worker_and_heartbeat_keeps_slow_work_alive(tmp_path, h264_video, monkeypatch):
    from app.video_processing import TimeSamplingReport

    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()

    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        _upload_and_select(store, runtime, h264_video, 'r2')
        store.start_batch('b1')

        # Controlled clock: expiry before renewal/fail/publish must reject old worker.
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10.0, now=1000.0)
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov, ttl_seconds=10.0, now=1000.0)
        ev_ref = runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
        cov = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)

        with pytest.raises(BatchConflict):
            store.renew_worker_lease('w1', 'tok-1', ttl_seconds=10.0, attempt_id='a1', now=1011.0)
        with pytest.raises(BatchConflict):
            store.fail_attempt_with_evidence('a1', 'w1', 'failed', 'late', lease_token='tok-1', now=1011.0)
        with pytest.raises(BatchConflict):
            store.publish_verified_attempt(
                'a1', 'w1', [], coverage=cov, frame_evidence=[(0, 0.0, ev_ref)],
                evidence_store=runtime.evidence, lease_token='tok-1', now=1011.0,
            )

        # New worker reclaims expired lease and completes r1+r2 even with callback slower than TTL.
        recovered = store.reconcile_interrupted(force_startup=False, now=1011.0)
        assert recovered['interrupted_attempts'] == ['a1']

        clock_lock = threading.Lock()
        logical_now = [2000.0]
        detecting = threading.Event()
        renewed_during_detection = threading.Event()
        heartbeat_count = [0]
        renew_lease = store.renew_worker_lease

        def clock():
            with clock_lock:
                return logical_now[0]

        def observed_renewal(*args, **kwargs):
            in_heartbeat = threading.current_thread().name == 'w2-hb'
            if in_heartbeat and detecting.is_set():
                with clock_lock:
                    logical_now[0] += 0.1
                result = renew_lease(*args, **kwargs)
                heartbeat_count[0] += 1
                if heartbeat_count[0] >= 4:
                    renewed_during_detection.set()
                return result
            return renew_lease(*args, **kwargs)

        monkeypatch.setattr(store, 'renew_worker_lease', observed_renewal)

        class SlowDetector:
            simulated = True

            def detect(self, image):
                if image.metadata.index == 0 and not renewed_during_detection.is_set():
                    detecting.set()
                    assert renewed_during_detection.wait(5), 'background heartbeat did not renew during detection'
                    detecting.clear()
                return [Detection(image.metadata, 'pothole', 0.9, (1, 1, 8, 8))]

        cfg = ProcessingConfig(
            limits=VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
            interval_seconds=1.0, max_source_frames=10, threshold=0.5,
            model_id='sim', weights_id='sim', config_id='cfg', dataset_id='none',
            sampling_policy='time-1.0s', lease_ttl_seconds=0.3, auto_close_all_succeeded=True,
        )
        worker = BatchWorker(store, runtime, SlowDetector(), cfg, worker_id='w2', clock=clock)
        store.retry_attempt('a1')
        steps = worker.run_until_idle()
        assert heartbeat_count[0] >= 4
        assert clock() >= 2000.4 - 1e-6
        assert [(s.report_id, s.status) for s in steps] == [('r1', 'succeeded'), ('r2', 'succeeded')]


def test_shutdown_timeout_keeps_runtime_alive_until_worker_exits(tmp_path, h264_video):
    import threading

    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('admin-pass'), secure_cookie=False)
    entered = threading.Event()
    release = threading.Event()
    callback_errors = []

    class BlockingDetector:
        simulated = True

        def detect(self, image):
            entered.set()
            assert release.wait(5)
            return [Detection(image.metadata, 'pothole', 0.8, (1, 1, 8, 8))]

    app = create_app(
        db_path, root, auth_cfg,
        max_upload_bytes=100_000, max_storage_bytes=1_000_000,
        detector_adapter=BlockingDetector(),
        processing_config=_make_config(auto_close=False),
        worker_shutdown_timeout=0.1,
    )
    headers = {'X-Road-Location': 'Jalan S', 'X-Observed-Date': '2026-11-30',
               'X-Consent': 'true', 'Content-Type': 'video/mp4'}
    runtime_ref = None
    worker_ref = None
    try:
        with TestClient(app) as client:
            r1 = client.post('/reports', headers=headers, content=h264_video.read_bytes()).json()['id']
            login = client.post('/auth/login', json={'password': 'admin-pass'},
                                headers={'X-Requested-With': 'XMLHttpRequest'})
            csrf = {'X-CSRF-Token': login.json()['csrf_token']}
            client.post(f'/admin/reports/{r1}/select', headers=csrf)
            assert client.post('/admin/batches/start', headers=csrf).status_code == 201
            assert entered.wait(5)
            runtime_ref = app.state.storage_runtime
            worker_ref = app.state.batch_worker

        # Lifespan returned after timeout, but StorageRuntime must not be closed while worker is still active.
        assert worker_ref.status()['state'] == 'timed_out'
        assert runtime_ref.quota._root_fd is not None
    finally:
        release.set()

    # Wait for background worker to finish and release deferred runtime cleanly.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and runtime_ref.quota._root_fd is not None:
        time.sleep(0.05)
    assert not callback_errors
    assert runtime_ref.quota._root_fd is None
    assert worker_ref.status()['state'] == 'stopped'


def test_cooperative_cancel_kills_subprocess_promptly(tmp_path, monkeypatch):
    import app.video_processing as vp

    real_popen = subprocess.Popen
    children = []

    def slow_child(args, **kwargs):
        proc = real_popen(['python3', '-c', 'import time; time.sleep(30)'], **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(vp.subprocess, 'Popen', slow_child)
    t0 = time.monotonic()
    with pytest.raises(vp.VideoError, match='cancelled'):
        vp._run_bounded(['unused'], time.monotonic() + 10, 1024, 1024, should_cancel=lambda: time.monotonic() - t0 > 0.08)
    assert time.monotonic() - t0 < 2.0
    assert len(children) == 1 and children[0].returncode is not None


def test_b4_recovery_reconciles_missing_corrupt_and_orphan_evidence_idempotently(tmp_path, h264_video):
    import os

    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    auth_cfg = AuthConfig(hash_password('admin-pass'), secure_cookie=False)
    app = create_app(
        db_path, root, auth_cfg,
        max_upload_bytes=100_000, max_storage_bytes=1_000_000,
        detector_adapter=LabeledFixtureDetector(), processing_config=_make_config(auto_close=False),
    )
    upload_headers = {'X-Road-Location': 'Jalan R', 'X-Observed-Date': '2026-11-30',
                      'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    with TestClient(app) as client:
        login = client.post('/auth/login', json={'password': 'admin-pass'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        r1 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        r2 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        r3 = client.post('/reports', headers=upload_headers, content=h264_video.read_bytes()).json()['id']
        for rid in (r1, r2, r3):
            assert client.post(f'/admin/reports/{rid}/select', headers=csrf).status_code == 200
        batch_id = client.post('/admin/batches/start', headers=csrf).json()['batch_id']

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            st = client.get(f'/admin/batches/{batch_id}').json()
            if st['counts']['succeeded'] == 3:
                break
            time.sleep(0.05)
        assert st['counts']['succeeded'] == 3

        # Add review record on r1 to verify recovery never alters review/consent decisions.
        r1_att = client.get(f'/admin/reports/{r1}/results').json()['current_result']['attempt_id']
        store = BatchStore(db_path)
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO reviews(id, report_id, attempt_id, disposition, reviewer, reviewed_at) "
                "VALUES ('rev-1', ?, ?, 'confirmed', 'admin', '2026-11-30T00:00:00Z')",
                (r1, r1_att),
            )

        result2 = client.get(f'/admin/reports/{r2}/results').json()['current_result']
        result3 = client.get(f'/admin/reports/{r3}/results').json()['current_result']
        ref2 = result2['detections'][0]['evidence_ref']
        ref3 = result3['detections'][0]['evidence_ref']
        path2 = root / 'bundles' / store.get_attempt_manifest(result2['attempt_id'])['bundle_id'] / ref2
        path3 = root / 'bundles' / store.get_attempt_manifest(result3['attempt_id'])['bundle_id'] / ref3
        # Simulate disk loss on r2 and corrupt PPM bytes on r3, plus an orphan evidence file from pre-commit crash.
        path2.unlink()
        os.chmod(path3, 0o600)
        path3.write_bytes(b'corrupt-ppm-payload')
        orphan_ref = app.state.storage_runtime.evidence.save(b'P6\n1 1\n255\n\x01\x02\x03')

        # Idempotent startup recovery reports missing, corrupt, and orphan without deleting anything.
        worker = app.state.batch_worker
        rep1 = worker.recover_on_startup(force_startup=True)
        rep2 = worker.recover_on_startup(force_startup=True)
        assert rep1['missing_evidence_references'] == [ref2]
        assert rep1['corrupt_evidence_references'] == [ref3]
        assert [item['name'] for item in rep1['unreferenced_final']] == [orphan_ref]
        assert rep2 == rep1
        assert (root / orphan_ref).is_file()

        # Results endpoint marks missing/corrupt results unverified; valid r1 remains verified.
        res1 = client.get(f'/admin/reports/{r1}/results').json()
        res2 = client.get(f'/admin/reports/{r2}/results').json()
        res3 = client.get(f'/admin/reports/{r3}/results').json()
        assert res1['current_result']['evidence_integrity'] == 'verified'
        assert res1['current_result']['verified'] is True
        assert res2['current_result']['evidence_integrity'] == 'corrupt_or_missing'
        assert res2['current_result']['verified'] is False
        assert res3['current_result']['evidence_integrity'] == 'corrupt_or_missing'
        assert res3['current_result']['verified'] is False
        assert client.get(f'/admin/reports/{r2}/evidence/{ref2}').status_code == 404
        assert client.get(f'/admin/reports/{r3}/evidence/{ref3}').status_code == 404

        with store.connect() as conn:
            assert conn.execute("SELECT disposition FROM reviews WHERE id='rev-1'").fetchone() == ('confirmed',)
            assert conn.execute("SELECT count(*) FROM report_consents WHERE consent=1").fetchone() == (3,)


def test_b5_succeeded_report_cannot_reenter_new_batch_and_active_selection_locked(tmp_path, h264_video):
    db_path = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(db_path)
    store.initialize()

    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        # Selection cannot be modified while report is in an active batch.
        with pytest.raises(BatchConflict):
            store.deselect('r1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config(), worker_id='w-b5')
        steps = worker.run_until_idle()
        assert [(s.report_id, s.status) for s in steps] == [('r1', 'succeeded')]

        # Already-succeeded report r1 cannot enter a new batch or be re-selected.
        with pytest.raises(ValueError, match='no eligible selected reports'):
            store.start_batch('b2')
        with pytest.raises(BatchConflict):
            store.select('r1')

        # A new pending report r2 can enter b2, and r1 is excluded.
        _upload_and_select(store, runtime, h264_video, 'r2')
        store.start_batch('b2')
        assert store.members('b2') == ['r2']


def test_b6_runtime_config_unconfigured_503_and_explicit_demo_fixture_mode(tmp_path, h264_video):
    import os
    import subprocess as sp
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith('POTHOLE_')}
    env.update({
        'POTHOLE_ADMIN_PASSWORD_HASH': hash_password('test-password'),
        'POTHOLE_DATABASE_PATH': str(tmp_path / 'db1.sqlite'),
        'POTHOLE_PRIVATE_STORAGE_PATH': str(tmp_path / 'priv1'),
        'POTHOLE_LOCAL_INSECURE_COOKIE': '1',
    })
    code_unconf = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app) as c:\n"
        "    assert c.get('/health').json() == {'status': 'ok', 'ai_ready': False}\n"
        "    assert c.get('/admin/worker/status').status_code == 401\n"
        "    l = c.post('/auth/login', json={'password':'test-password'}, headers={'X-Requested-With':'XMLHttpRequest'})\n"
        "    ws = c.get('/admin/worker/status').json()\n"
        "    assert ws['worker_configured'] is False and ws['detector_mode'] == 'unconfigured' and ws['ai_ready'] is False, ws\n"
        "    r = c.post('/admin/batches/start', headers={'X-CSRF-Token': l.json()['csrf_token']})\n"
        "    assert r.status_code == 503, r.text\n"
    )
    res1 = sp.run([sys.executable, '-c', code_unconf], env=env, capture_output=True, text=True)
    assert res1.returncode == 0, res1.stderr

    # Explicit opt-in demo fixture mode runs BatchWorker with simulated-fixture provenance.
    env_demo = dict(env)
    env_demo.update({
        'POTHOLE_DATABASE_PATH': str(tmp_path / 'db2.sqlite'),
        'POTHOLE_PRIVATE_STORAGE_PATH': str(tmp_path / 'priv2'),
        'POTHOLE_DEMO_FIXTURE_MODE': '1',
    })
    code_demo = (
        "import time\n"
        "from pathlib import Path\n"
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        f"video = Path({str(h264_video)!r}).read_bytes()\n"
        "with TestClient(app) as c:\n"
        "    assert c.get('/health').json() == {'status': 'ok', 'ai_ready': False}\n"
        "    up = c.post('/reports', headers={'X-Road-Location':'A','X-Observed-Date':'2026-11-30','X-Consent':'true','Content-Type':'video/mp4'}, content=video)\n"
        "    assert up.status_code == 201\n"
        "    rid = up.json()['id']\n"
        "    l = c.post('/auth/login', json={'password':'test-password'}, headers={'X-Requested-With':'XMLHttpRequest'})\n"
        "    csrf = {'X-CSRF-Token': l.json()['csrf_token']}\n"
        "    ws = c.get('/admin/worker/status').json()\n"
        "    assert ws['worker_configured'] is True and ws['detector_mode'] == 'simulated_fixture' and ws['ai_ready'] is False, ws\n"
        "    assert c.post(f'/admin/reports/{rid}/select', headers=csrf).status_code == 200\n"
        "    b = c.post('/admin/batches/start', headers=csrf)\n"
        "    assert b.status_code == 201, b.text\n"
        "    bid = b.json()['batch_id']\n"
        "    for _ in range(100):\n"
        "        st = c.get(f'/admin/batches/{bid}').json()\n"
        "        if st['counts']['succeeded'] == 1: break\n"
        "        time.sleep(0.05)\n"
        "    assert st['counts']['succeeded'] == 1\n"
        "    res = c.get(f'/admin/reports/{rid}/results').json()\n"
        "    assert res['current_result']['provenance']['model_id'] == 'simulated-fixture'\n"
    )
    res2 = sp.run([sys.executable, '-c', code_demo], env=env_demo, capture_output=True, text=True)
    assert res2.returncode == 0, res2.stderr


def test_shutdown_after_admission_allows_inflight_publication_to_commit(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    runtime = StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                             max_upload_bytes=100_000, max_evidence_bytes=20_000)
    _upload_and_select(store, runtime, h264_video, 'r1')
    store.start_batch('b1')
    worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config())
    publishing, release, closed = threading.Event(), threading.Event(), threading.Event()
    original_publish = store.publish_verified_attempt

    def paused_publish(*args, **kwargs):
        publishing.set()
        assert release.wait(5)
        return original_publish(*args, **kwargs)

    monkeypatch.setattr(store, 'publish_verified_attempt', paused_publish)
    worker.start_background()
    worker.wake()
    try:
        assert publishing.wait(5)
        # Shutdown arrives after publication_allowed() admitted the commit.
        assert not worker.stop(timeout=0.05)
        assert runtime.quota._root_fd is not None
        worker.set_on_stopped(lambda: (runtime.close(), closed.set()))
        assert not closed.is_set()
        release.set()
        assert closed.wait(5)
        assert worker.stop(timeout=2)
        res = store.get_report_results('r1')
        assert res['current_result'] is not None
        assert res['current_result']['status'] == 'succeeded'
        assert [a['status'] for a in res['attempts']] == ['succeeded']
        assert runtime.quota._root_fd is None
    finally:
        release.set()
        worker.stop(timeout=3)
        if runtime.quota._root_fd is not None:
            runtime.close()


def test_post_publication_error_fences_lease_loss_instead_of_reporting_failed(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    clock = [1000.0]
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(),
                             replace(_make_config(), lease_ttl_seconds=10.0),
                             worker_id='w1', clock=lambda: clock[0])

        from app.attempt_publication import AttemptBundleWriter

        def corrupt_and_expire(_writer, _ref):
            clock[0] = 1011.0
            raise FileNotFoundError('missing evidence')

        monkeypatch.setattr(AttemptBundleWriter, 'read', corrupt_and_expire)
        result = worker.run_once()
        assert result is not None
        assert result.status == 'conflict'
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts WHERE id=?', (result.attempt_id,)).fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
