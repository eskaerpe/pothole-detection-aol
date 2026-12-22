import pytest

from app.attempt_publication import AttemptBundleWriter
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


@pytest.mark.parametrize('lease_state', ['expired', 'transferred'])
def test_publication_io_failure_fences_stale_worker(tmp_path, h264_video, monkeypatch, lease_state):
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
        provenance = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda *_: provenance,
                                 ttl_seconds=10, now=clock[0])
        finalize = AttemptBundleWriter.finalize
        preserved = {}

        def fail_after_rename(writer):
            finalize(writer)
            bundle = root / 'bundles' / writer._token
            preserved['path'] = bundle
            preserved['files'] = {p.name: p.read_bytes() for p in bundle.iterdir() if p.is_file()}
            clock[0] = 1011.0
            if lease_state == 'transferred':
                store.acquire_worker_lease('w2', 'tok-2', ttl_seconds=10, now=clock[0])
            raise OSError('injected post-rename failure')

        monkeypatch.setattr(AttemptBundleWriter, 'finalize', fail_after_rename)
        config = _make_config()
        with pytest.raises(BatchConflict):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        assert preserved['files']
        assert {p.name: p.read_bytes() for p in preserved['path'].iterdir() if p.is_file()} == preserved['files']
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
            assert conn.execute('SELECT count(*) FROM attempt_manifests').fetchone()[0] == 0


def test_successful_bundle_read_after_lease_expiry_fences_publication(tmp_path, h264_video, monkeypatch):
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
        provenance = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda *_: provenance,
                                 ttl_seconds=10, now=clock[0])
        original = AttemptBundleWriter.read
        calls = []

        def expire_after_read(self, ref):
            result = original(self, ref)
            calls.append(ref)
            clock[0] = 1011.0
            return result

        monkeypatch.setattr(AttemptBundleWriter, 'read', expire_after_read)
        config = _make_config()
        with pytest.raises(BatchConflict):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        assert calls
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'processing'
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
            assert conn.execute('SELECT count(*) FROM attempt_manifests').fetchone()[0] == 0
