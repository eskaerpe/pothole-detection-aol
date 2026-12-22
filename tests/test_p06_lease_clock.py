import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.worker import BatchWorker
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


class LockClock:
    def __init__(self, store, monkeypatch):
        self.value = 1000.0
        connect = store.connect
        clock = self

        class Connection:
            def __init__(self):
                self.conn = connect()

            def __enter__(self):
                self.conn.__enter__()
                return self

            def __exit__(self, *args):
                return self.conn.__exit__(*args)

            def execute(self, sql, *args):
                result = self.conn.execute(sql, *args)
                if sql == 'BEGIN IMMEDIATE':
                    clock.value = 1011.0
                return result

            def __getattr__(self, name):
                return getattr(self.conn, name)

        monkeypatch.setattr(store, 'connect', Connection)

    def __call__(self):
        return self.value


def setup_attempt(tmp_path, h264_video):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    runtime = StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                             max_upload_bytes=100_000, max_evidence_bytes=20_000)
    runtime.__enter__()
    _upload_and_select(store, runtime, h264_video, 'r1')
    store.start_batch('b1')
    store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=10, now=1000.0)
    return store, runtime


@pytest.mark.parametrize('operation', ['acquire', 'renew', 'claim', 'reconcile'])
def test_lease_operations_sample_clock_after_lock(tmp_path, h264_video, monkeypatch, operation):
    store, runtime = setup_attempt(tmp_path, h264_video)
    try:
        if operation == 'reconcile':
            prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
            store.claim_next_attempt('b1', 'w1', 'tok-1', lambda *_: prov, ttl_seconds=10, now=1000.0)
        clock = LockClock(store, monkeypatch)
        if operation == 'acquire':
            store.acquire_worker_lease('w2', 'tok-2', ttl_seconds=10, now=clock)
            with store.connect() as conn:
                assert conn.execute('SELECT worker, lease_expires_at FROM worker_leases').fetchone() == ('w2', '1970-01-01T00:17:01.000Z')
        elif operation == 'renew':
            with pytest.raises(BatchConflict):
                store.renew_worker_lease('w1', 'tok-1', ttl_seconds=10, now=clock)
        elif operation == 'claim':
            with pytest.raises(BatchConflict):
                store.claim_next_attempt('b1', 'w1', 'tok-1', lambda *_: None, ttl_seconds=10, now=clock)
        else:
            assert store.reconcile_interrupted(now=clock)['interrupted_attempts'] == ['a1']
    finally:
        runtime.__exit__(None, None, None)


def test_worker_unexpected_failure_passes_live_clock(tmp_path, h264_video, monkeypatch):
    import app.worker as worker_mod

    store, runtime = setup_attempt(tmp_path, h264_video)
    try:
        # Remove the setup lease so the worker can acquire its own.
        store.release_worker_lease('w1', 'tok-1')
        clock = [1000.0]
        original = store.fail_attempt_with_evidence
        observed = []

        def fail_after_expiry(*args, **kwargs):
            observed.append(kwargs['now'])
            clock[0] = 1031.0
            return original(*args, **kwargs)

        def explode(*args, **kwargs):
            raise RuntimeError('unexpected')

        monkeypatch.setattr(store, 'fail_attempt_with_evidence', fail_after_expiry)
        monkeypatch.setattr(worker_mod, 'process_attempt_video', explode)
        worker = BatchWorker(store, runtime, LabeledFixtureDetector(), _make_config(),
                             worker_id='w1', clock=lambda: clock[0])
        worker.run_until_idle()
        assert len(observed) == 1 and callable(observed[0])
        with store.connect() as conn:
            assert conn.execute('SELECT status FROM attempts').fetchone() == ('processing',)
    finally:
        runtime.__exit__(None, None, None)
