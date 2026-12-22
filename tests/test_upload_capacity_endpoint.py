from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app
from app.private_upload import PrivateUploadStore, UploadRejected

HEADERS = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27',
           'X-Consent': 'true', 'Content-Type': 'video/mp4'}


def make_app(tmp_path, **kwargs):
    return create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                      AuthConfig(hash_password('password')), max_upload_bytes=100, **kwargs)


def test_capacity_counts_nested_temporary_files_before_reading_body(tmp_path):
    app = make_app(tmp_path, max_storage_bytes=250)
    temp = tmp_path / 'private' / 'work'
    temp.mkdir()
    (temp / 'partial').write_bytes(b'x' * 51)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 503


def test_failed_upload_releases_capacity(tmp_path, monkeypatch):
    app = make_app(tmp_path, max_active_uploads=1, max_storage_bytes=200)
    def reject(*args):
        raise UploadRejected('invalid')
    monkeypatch.setattr(PrivateUploadStore, 'save_reserved', reject)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 422
        assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 422


def test_concurrent_upload_is_rejected_and_slot_released(tmp_path, monkeypatch):
    app = make_app(tmp_path, max_active_uploads=1, max_storage_bytes=400)
    started, finish = Event(), Event()
    def block(*args):
        started.set()
        assert finish.wait(10)
        raise UploadRejected('invalid')
    monkeypatch.setattr(PrivateUploadStore, 'save_reserved', block)
    with TestClient(app) as client:
        statuses = []
        worker = Thread(target=lambda: statuses.append(client.post('/reports', headers=HEADERS, content=b'x').status_code))
        worker.start()
        try:
            assert started.wait(10)
            assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 503
        finally:
            finish.set()
            worker.join(10)
        assert statuses == [422]
        assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 422


def test_capacity_scan_failure_is_closed(tmp_path, monkeypatch):
    app = make_app(tmp_path, max_storage_bytes=200)
    def fail(*args, **kwargs):
        raise OSError('unavailable')
    monkeypatch.setattr('app.main.os.scandir', fail)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'x').status_code == 503


def test_capacity_rejects_invalid_configuration(tmp_path):
    with pytest.raises(ValueError):
        make_app(tmp_path, max_storage_bytes=199)
