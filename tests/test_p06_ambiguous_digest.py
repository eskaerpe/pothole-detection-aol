import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app
from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


def test_committed_digest_mismatch_never_relabels_success_failed(tmp_path, h264_video, monkeypatch):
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

        def commit_then_mismatch(*args, **kwargs):
            original(*args, **kwargs)
            with store.connect() as conn:
                assert conn.execute('SELECT manifest_digest FROM attempt_manifests WHERE attempt_id=?', ('a1',)).fetchone()[0] != '0' * 64
                triggers = conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='attempt_manifests'").fetchall()
                for (name,) in triggers:
                    conn.execute('DROP TRIGGER "' + name.replace('"', '""') + '"')
                assert conn.execute('UPDATE attempt_manifests SET manifest_digest=? WHERE attempt_id=?', ('0' * 64, 'a1')).rowcount == 1
            with store.connect() as conn:
                assert conn.execute('SELECT manifest_digest FROM attempt_manifests WHERE attempt_id=?', ('a1',)).fetchone()[0] == '0' * 64
            raise sqlite3.OperationalError('injected post-commit ambiguity')

        monkeypatch.setattr(store, 'publish_verified_attempt', commit_then_mismatch)
        config = _make_config()
        with pytest.raises(BatchConflict, match='publication outcome cannot be established'):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold)
        result = store.get_report_results('r1')
        assert result['current_result']['attempt_id'] == 'a1'
        assert result['attempts'][0]['status'] == 'succeeded'
