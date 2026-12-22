import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.batch_store import BatchStore
from app.main import create_app
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, h264_video


class EmptyDetector:
    simulated = True

    def detect(self, image):
        return []


@pytest.mark.parametrize('empty', [False, True])
def test_http_worker_bundle_db_consistency_across_full_restart(tmp_path, h264_video, empty):
    db = tmp_path / 'db.sqlite'
    root = tmp_path / 'private'
    auth = AuthConfig(hash_password('admin-pass'), secure_cookie=False)

    def new_app():
        return create_app(db, root, auth, max_upload_bytes=100_000,
                          max_storage_bytes=1_000_000,
                          detector_adapter=EmptyDetector() if empty else LabeledFixtureDetector(),
                          processing_config=_make_config(auto_close=False))

    def login(client):
        response = client.post('/auth/login', json={'password': 'admin-pass'},
                               headers={'X-Requested-With': 'XMLHttpRequest'})
        assert response.status_code == 200
        return {'X-CSRF-Token': response.json()['csrf_token']}

    app = new_app()
    with TestClient(app) as client:
        headers = {'X-Road-Location': 'Synthetic road', 'X-Observed-Date': '2026-11-30',
                   'X-Consent': 'true', 'Content-Type': 'video/mp4'}
        upload = client.post('/reports', headers=headers, content=h264_video.read_bytes())
        assert upload.status_code == 201
        report = upload.json()['id']
        assert client.get(f'/admin/reports/{report}/results').status_code == 401
        csrf = login(client)
        assert client.post(f'/admin/reports/{report}/select', headers=csrf).status_code == 200
        started = client.post('/admin/batches/start', headers=csrf)
        assert started.status_code == 201
        batch = started.json()['batch_id']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            progress = client.get(f'/admin/batches/{batch}').json()
            if progress['counts']['succeeded'] or progress['counts']['failed']:
                break
            time.sleep(0.05)
        assert progress['counts']['succeeded'] == 1
        assert progress['counts']['failed'] == 0
        response = client.get(f'/admin/reports/{report}/results')
        assert response.status_code == 200
        result = response.json()['current_result']
        assert len(result['detections']) == (0 if empty else 2)
        assert len(result['evidence_frames']) == 2
        attempt = result['attempt_id']
        binding = BatchStore(db).get_attempt_manifest(attempt)
        assert binding is not None
        bundle = root / 'bundles' / binding['bundle_id']
        assert hashlib.sha256((bundle / 'manifest.json').read_bytes()).hexdigest() == binding['manifest_digest']
        refs = {item['evidence_ref'] for item in result['evidence_frames']}
        assert refs == {item['file_id'] for item in binding['files']}
        for item in binding['files']:
            raw = (bundle / item['file_id']).read_bytes()
            assert len(raw) == item['byte_length']
            assert hashlib.sha256(raw).hexdigest() == item['sha256']
            served = client.get(f"/admin/reports/{report}/evidence/{item['file_id']}")
            assert served.status_code == 200
            assert served.content == raw

    restarted = new_app()
    with TestClient(restarted) as client:
        recovery = restarted.state.batch_worker.last_recovery_report
        assert recovery is not None
        assert not recovery['publication_inventory']['orphan_bundles']
        login(client)
        after = client.get(f'/admin/reports/{report}/results')
        assert after.status_code == 200
        assert after.json()['current_result'] == result
        assert BatchStore(db).get_attempt_manifest(attempt) == binding
        for item in binding['files']:
            served = client.get(f"/admin/reports/{report}/evidence/{item['file_id']}")
            assert served.status_code == 200
            assert hashlib.sha256(served.content).hexdigest() == item['sha256']
