from contextlib import contextmanager
from unittest.mock import patch

from app.video_evidence import process_attempt_video
from app.video_processing import VideoLimits
from test_p05_integrated_pipeline import (
    LabeledSyntheticDetector, _setup_claimed_attempt, h264_video,
)


def test_authorization_binding_survives_concurrent_current_result_removal(tmp_path, h264_video):
    store, runtime, _ = _setup_claimed_attempt(tmp_path, h264_video)
    process_attempt_video(
        store, runtime, 'a1', 'worker-1',
        VideoLimits(100_000, 10, 64, 64, 10, 1, 10),
        1, 10, LabeledSyntheticDetector(), 0.5,
    )
    ref = store.get_report_results('r1')['current_result']['evidence_frames'][0]['evidence_ref']
    connect = store.connect
    with connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'

    removed = []

    class InterleavedConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, parameters=()):
            cursor = self.conn.execute(sql, parameters)
            # Keep the real SELECT cursor alive while a second connection commits.
            if 'SELECT a.id' in sql and 'FROM current_results c' in sql:
                with connect() as writer:
                    changed = writer.execute(
                        'DELETE FROM current_results WHERE report_id=?', ('r1',),
                    ).rowcount
                removed.append(changed)
            return cursor

    @contextmanager
    def interleaved_connect():
        with connect() as conn:
            yield InterleavedConnection(conn)

    with patch.object(store, 'connect', interleaved_connect):
        bound_attempt = store.authorized_report_evidence_attempt('r1', ref)
    assert removed == [1]
    assert bound_attempt == 'a1'
    assert store.authorized_report_evidence_attempt('r1', ref) is None

from app.auth import AuthConfig, hash_password
from app.main import create_app


def test_report_route_resolves_authorization_and_attempt_in_one_snapshot(tmp_path):
    from fastapi.testclient import TestClient
    from app.batch_store import BatchStore

    app = create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                     AuthConfig(hash_password('secret-pw'), secure_cookie=False, session_seconds=60))
    with TestClient(app) as client:
        login = client.post('/auth/login', json={'password': 'secret-pw'},
                            headers={'X-Requested-With': 'XMLHttpRequest'})
        assert login.status_code == 200
        with patch.object(BatchStore, 'authorized_report_evidence_attempt', return_value=None, create=True) as check:
            response = client.get('/admin/reports/report/evidence/' + 'a' * 64)
        assert response.status_code == 404
        check.assert_called_once_with('report', 'a' * 64)
