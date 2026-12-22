import sqlite3

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance
from app.storage_quota import StorageRuntime
from app.video_evidence import VideoEvidenceError, process_attempt_video
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, _upload_and_select, h264_video


def test_commit_and_rollback_errors_leave_publication_unconfirmed(tmp_path, h264_video, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s'), 'w1')
        original = store.connect
        seen = []
        denied = []

        def inject_only_publication(*args, **kwargs):
            def connect():
                connection = sqlite3.connect(store.path, timeout=10)
                connection.execute('PRAGMA foreign_keys = ON')
                def authorize(action, operation, _arg2, _db, _trigger):
                    if action == sqlite3.SQLITE_TRANSACTION and operation in ('COMMIT', 'ROLLBACK'):
                        denied.append(operation)
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                connection.set_authorizer(authorize)
                seen.append(connection)
                return connection
            monkeypatch.setattr(store, 'connect', connect)
            try:
                return original_publish(*args, **kwargs)
            finally:
                monkeypatch.setattr(store, 'connect', original)
                for connection in seen:
                    connection.close()

        original_publish = store.publish_verified_attempt
        monkeypatch.setattr(store, 'publish_verified_attempt', inject_only_publication)
        config = _make_config()
        with pytest.raises(VideoEvidenceError, match='result publication failed'):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold)
        assert denied == ['COMMIT', 'ROLLBACK']
        with original() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'failed'
            assert conn.execute("SELECT count(*) FROM current_results WHERE attempt_id='a1'").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM attempt_manifests WHERE attempt_id='a1'").fetchone()[0] == 0


@pytest.mark.parametrize('readback_fails', [False, True])
def test_publication_error_without_commit_fails_closed(tmp_path, h264_video, monkeypatch, readback_fails):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _upload_and_select(store, runtime, h264_video, 'r1')
        store.start_batch('b1')
        store.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'time-1.0s'), 'w1')
        original_connect = store.connect

        def fail_publication(*args, **kwargs):
            if readback_fails:
                def fail_connect():
                    raise sqlite3.OperationalError('injected readback failure')
                monkeypatch.setattr(store, 'connect', fail_connect)
            raise sqlite3.OperationalError('injected before commit')

        monkeypatch.setattr(store, 'publish_verified_attempt', fail_publication)
        config = _make_config()
        with pytest.raises(sqlite3.OperationalError if readback_fails else VideoEvidenceError):
            process_attempt_video(store, runtime, 'a1', 'w1', config.limits,
                                  config.interval_seconds, config.max_source_frames,
                                  LabeledFixtureDetector(), config.threshold)
        with original_connect() as conn:
            status = conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0]
            assert status == ('processing' if readback_fails else 'failed')
            assert conn.execute('SELECT count(*) FROM current_results').fetchone()[0] == 0
            assert conn.execute('SELECT count(*) FROM attempt_manifests').fetchone()[0] == 0
