import subprocess
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app


def test_upload_select_do_not_infer_and_selection_is_protected(client, tmp_path):
    video = tmp_path / 'select.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2', '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    headers = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27', 'X-Consent': 'true', 'Content-Type': 'video/mp4'}
    report_id = client.post('/reports', content=video.read_bytes(), headers=headers).json()['id']
    url = f'/admin/reports/{report_id}/select'
    assert client.post(url).status_code == 401
    login = client.post('/auth/login', json={'password': 'password'}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert client.post(url).status_code == 403
    csrf = {'X-CSRF-Token': login.json()['csrf_token']}
    assert client.post('/admin/reports/missing/select', headers=csrf).status_code == 404
    assert client.post(url, headers=csrf).status_code == 200
    assert client.post(url, headers=csrf).status_code == 409
    assert client.get('/admin/reports').json()[0]['selection'] == 'selected'
    with sqlite3.connect(tmp_path / 'db.sqlite') as db:
        assert db.execute('SELECT count(*) FROM batches').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM attempts').fetchone()[0] == 0


def test_upload_db_failure_rolls_back_metadata_and_file(client, tmp_path):
    video = tmp_path / 'rollback.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2', '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    with sqlite3.connect(tmp_path / 'db.sqlite') as db:
        db.execute("CREATE TRIGGER fail_consent BEFORE INSERT ON report_consents BEGIN SELECT RAISE(ABORT, 'injected'); END")
    headers = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27', 'X-Consent': 'true', 'Content-Type': 'video/mp4'}
    with pytest.raises(sqlite3.IntegrityError):
        client.post('/reports', content=video.read_bytes(), headers=headers)
    with sqlite3.connect(tmp_path / 'db.sqlite') as db:
        assert db.execute('SELECT count(*) FROM reports').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM report_consents').fetchone()[0] == 0
    root = tmp_path / 'private'
    assert {p.name for p in root.iterdir()} == {'bundles', 'staging'}
    assert all(p.is_dir() and not p.is_symlink() and not list(p.iterdir()) for p in root.iterdir())


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                     AuthConfig(hash_password('password'), secure_cookie=False), max_upload_bytes=100000)
    with TestClient(app) as test_client:
        yield test_client


def test_upload_inbox_media_and_security(client, tmp_path):
    video = tmp_path / 'video.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2', '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    headers = {'X-Road-Location': 'Jalan A', 'X-Observed-Date': '2026-11-27', 'X-Consent': 'true', 'Content-Type': 'video/mp4'}
    assert client.get('/admin/reports').status_code == 401
    assert client.post('/reports', content=video.read_bytes(), headers={**headers, 'X-Consent': 'false'}).status_code == 422
    result = client.post('/reports', content=video.read_bytes(), headers=headers)
    assert result.status_code == 201, result.text
    report_id = result.json()['id']
    assert client.get(f'/admin/reports/{report_id}/media').status_code == 401
    login = client.post('/auth/login', json={'password': 'password'}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert login.status_code == 200
    reports = client.get('/admin/reports').json()
    assert reports[0]['id'] == report_id and reports[0]['consent'] is True
    assert client.get(f'/admin/reports/{report_id}/media').content == video.read_bytes()
    assert client.get('/admin/reports/missing/media').status_code == 404


def test_upload_invalid_and_oversized(client):
    headers = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27', 'X-Consent': 'true', 'Content-Type': 'video/mp4'}
    assert client.post('/reports', content=b'bad', headers=headers).status_code == 422
    assert client.post('/reports', content=b'x' * 100001, headers=headers).status_code == 413
    assert client.post('/reports', content=b'bad', headers={**headers, 'X-Observed-Date': 'bad'}).status_code == 422
