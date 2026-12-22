import pytest

from app.attempt_publication import AttemptBundleWriter
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


def test_expiry_during_evidence_verification_fences_publication(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    clock = [1000.0]
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=clock[0])
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov,
                                 ttl_seconds=10, now=clock[0])
        read = AttemptBundleWriter.read

        def expire_during_read(writer, ref):
            result = read(writer, ref)
            clock[0] = 1011.0
            return result

        monkeypatch.setattr(AttemptBundleWriter, 'read', expire_during_read)
        config = _make_config()
        with pytest.raises(BatchConflict):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0


def test_failure_fences_lease_expiring_while_waiting_for_write_lock(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    clock = [1000.0]
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=clock[0])
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov,
                                 ttl_seconds=10, now=clock[0])
        original_connect = store.connect

        class LockDelay:
            def __init__(self, conn):
                self.conn = conn
            def __enter__(self):
                self.conn.__enter__()
                return self
            def __exit__(self, *args):
                return self.conn.__exit__(*args)
            def execute(self, sql, *args):
                result = self.conn.execute(sql, *args)
                if sql == 'BEGIN IMMEDIATE':
                    clock[0] = 1011.0
                return result
            def __getattr__(self, name):
                return getattr(self.conn, name)

        monkeypatch.setattr(store, 'connect', lambda: LockDelay(original_connect()))
        def unavailable(_key):
            raise OSError('source unavailable')
        monkeypatch.setattr(runtime.upload, 'open', unavailable)
        config = _make_config()
        with pytest.raises(BatchConflict):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        with original_connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute("SELECT status, worker FROM batch_items WHERE batch_id='b1'").fetchone() == ('processing', 'w1')
            assert conn.execute('SELECT attempt_id FROM worker_leases').fetchone()[0] == 'a1'
            assert conn.execute('SELECT count(*) FROM attempt_evidence').fetchone()[0] == 0


@pytest.mark.parametrize('now', [1001.0, lambda: 1001.0])
def test_failure_preserves_clock_compatibility_and_ownership(tmp_path, h264_video, now):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=1000.0)
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov,
                                 ttl_seconds=10, now=1000.0)
        for worker, token in [('wrong-worker', 'tok-1'), ('w1', 'wrong-token')]:
            with pytest.raises(BatchConflict):
                store.fail_attempt_with_evidence('a1', worker, 'failed', 'error',
                                                 lease_token=token, now=now)
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
        store.fail_attempt_with_evidence('a1', 'w1', 'failed', 'error',
                                         lease_token='tok-1', now=now)
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'failed'


def test_publication_fences_lease_expiring_while_waiting_for_write_lock(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    clock = [1000.0]
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=clock[0])
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov,
                                 ttl_seconds=10, now=clock[0])
        original_connect = store.connect
        original_publish = store.publish_verified_attempt
        in_publish = [False]

        class LockDelay:
            def __init__(self, conn):
                self.conn = conn

            def __enter__(self):
                self.conn.__enter__()
                return self

            def __exit__(self, *args):
                return self.conn.__exit__(*args)

            def execute(self, sql, *args):
                result = self.conn.execute(sql, *args)
                if sql == 'BEGIN IMMEDIATE' and in_publish[0]:
                    clock[0] = 1011.0
                return result

            def __getattr__(self, name):
                return getattr(self.conn, name)

        def publish_with_delay(*args, **kwargs):
            in_publish[0] = True
            try:
                return original_publish(*args, **kwargs)
            finally:
                in_publish[0] = False

        monkeypatch.setattr(store, 'connect', lambda: LockDelay(original_connect()))
        monkeypatch.setattr(store, 'publish_verified_attempt', publish_with_delay)
        config = _make_config()
        with pytest.raises(BatchConflict):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        with original_connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
            assert tuple(conn.execute('SELECT worker, lease_token, attempt_id FROM worker_leases').fetchone()) == ('w1', 'tok-1', 'a1')


@pytest.mark.parametrize('now', [1001.0, lambda: 1001.0])
def test_claim_renew_and_publish_fence_wrong_owner_or_token(tmp_path, h264_video, now):
    from app.video_processing import TimeSamplingReport

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=1000.0)
        for worker, token in [('wrong-w', 'tok-1'), ('w1', 'wrong-tok')]:
            with pytest.raises(BatchConflict):
                store.renew_worker_lease(worker, token, ttl_seconds=10, now=now)
            with pytest.raises(BatchConflict):
                store.claim_next_attempt('b1', worker, token, lambda b, r: AttemptProvenance(r, b, 'ax', 'm', 'w', 'c', 'd', 'p'),
                                         ttl_seconds=10, now=now)

        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov, ttl_seconds=10, now=now)
        ref = runtime.evidence.save(b'P6\n1 1\n255\n\x00\x00\x00')
        cov = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)
        for worker, token in [('wrong-w', 'tok-1'), ('w1', 'wrong-tok')]:
            with pytest.raises(BatchConflict):
                store.publish_verified_attempt(
                    'a1', worker, [], coverage=cov, frame_evidence=[(0, 0.0, ref)],
                    evidence_store=runtime.evidence, lease_token=token, now=now,
                )
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
