import sqlite3

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


def test_committed_publication_is_not_relabelled_failed_when_caller_gets_error(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s'), 'w1')
        original = store.publish_verified_attempt

        def commit_then_error(*args, **kwargs):
            original(*args, **kwargs)
            raise sqlite3.OperationalError('injected post-commit error')

        monkeypatch.setattr(store, 'publish_verified_attempt', commit_then_error)
        config = _make_config()
        outcome = process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                        config.interval_seconds, config.max_source_frames,
                                        LabeledFixtureDetector(), config.threshold)
        assert outcome.attempt_id == 'a1'
        result = store.get_report_results('r1')
        assert result['current_result']['attempt_id'] == 'a1'
        assert result['current_result']['status'] == 'succeeded'
        assert result['attempts'][0]['status'] == 'succeeded'
        assert store.get_attempt_manifest('a1') is not None
