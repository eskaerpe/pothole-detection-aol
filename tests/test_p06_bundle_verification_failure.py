import pytest

from app.attempt_publication import AttemptBundleWriter
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import VideoEvidenceError, process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


@pytest.mark.parametrize('expire', [False, True])
def test_failed_bundle_verification_never_publishes_success(tmp_path, h264_video, monkeypatch, expire):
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
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda *_: prov,
                                 ttl_seconds=10, now=clock[0])

        def fail_read(self, ref):
            if expire:
                clock[0] = 1011.0
            raise FileNotFoundError('injected missing evidence')

        monkeypatch.setattr(AttemptBundleWriter, 'read', fail_read)
        config = _make_config()
        with pytest.raises(BatchConflict if expire else VideoEvidenceError):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold,
                                  lease_token='tok-1', now=lambda: clock[0])
        with store.connect() as conn:
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
            status = conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0]
            assert status == ('processing' if expire else 'failed')
