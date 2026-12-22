import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.batch_store import BatchStore
from app.contracts import AttemptProvenance
from app.main import create_app
from app.video_evidence import process_attempt_video
from app.video_processing import VideoLimits
from test_p05_integrated_pipeline import LabeledSyntheticDetector, h264_video


def test_bundle_http_authorization_integrity_and_tamper(tmp_path, h264_video):
    root = tmp_path / 'private'
    db = tmp_path / 'db.sqlite'
    app = create_app(db, root, AuthConfig(hash_password('secret-pw'), secure_cookie=False, session_seconds=60),
                     max_upload_bytes=100_000, max_storage_bytes=300_000)
    with TestClient(app) as client:
        upload = client.post('/reports', headers={'X-Road-Location': 'Road', 'X-Observed-Date': '2026-11-30',
                             'X-Consent': 'true', 'Content-Type': 'video/mp4'}, content=h264_video.read_bytes())
        assert upload.status_code == 201
        report = upload.json()['id']
        login = client.post('/auth/login', json={'password': 'secret-pw'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert client.post(f'/admin/reports/{report}/select', headers={'X-CSRF-Token': login.json()['csrf_token']}).status_code == 200
        store = BatchStore(db)
        store.start_batch('b1')
        store.claim_attempt(AttemptProvenance(report, 'b1', 'a1', 'fixture', 'w', 'cfg', 'none', 'time-1.0s'), 'worker')
        process_attempt_video(store, app.state.storage_runtime, 'a1', 'worker',
                              VideoLimits(100_000, 10, 64, 64, 10, 1, 10), 1, 10,
                              LabeledSyntheticDetector(), 0.5)
        result = client.get(f'/admin/reports/{report}/results').json()['current_result']
        ref = result['detections'][0]['evidence_ref']
        assert result['evidence_integrity'] == 'verified'
        assert client.get(f'/admin/reports/{report}/evidence/{ref}').status_code == 200
        assert client.get(f'/admin/attempts/a1/evidence/{ref}').status_code == 200
        assert client.get(f'/admin/attempts/other/evidence/{ref}').status_code == 404
        manifest = store.get_attempt_manifest('a1')
        target = root / 'bundles' / manifest['bundle_id'] / ref
        data = target.read_bytes()
        target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        assert client.get(f'/admin/reports/{report}/evidence/{ref}').status_code == 404
        result = client.get(f'/admin/reports/{report}/results').json()['current_result']
        assert result['evidence_integrity'] == 'corrupt_or_missing'
        assert ref in result['broken_evidence_references']
