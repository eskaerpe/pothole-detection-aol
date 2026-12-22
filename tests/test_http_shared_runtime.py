import errno
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app
from app.private_upload import PrivateUploadStore
from app.storage_quota import QuotaUnavailable

HEADERS = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27',
           'X-Consent': 'true', 'Content-Type': 'video/mp4'}


def make_app(tmp_path, **kwargs):
    return create_app(tmp_path / 'db', tmp_path / 'private', AuthConfig(hash_password('password')),
                      max_upload_bytes=10, max_storage_bytes=20, **kwargs)


def test_http_reserves_two_copies_from_shared_runtime(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        runtime = app.state.storage_runtime
        monkeypatch.setattr(runtime.upload, '_validate', lambda _: None)
        with runtime.quota.reserve(1):
            assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 201
        with pytest.raises(QuotaUnavailable):
            with runtime.quota.reserve(18):
                pass
    with pytest.raises(QuotaUnavailable):
        with runtime.quota.reserve(1):
            pass


def test_active_slot_and_cleanup_on_rejection(tmp_path, monkeypatch):
    app = make_app(tmp_path, max_active_uploads=1)
    entered, release = threading.Event(), threading.Event()
    def reject(self, root, stream, persist):
        entered.set()
        assert release.wait(5)
        from app.private_upload import UploadRejected
        raise UploadRejected('invalid')
    monkeypatch.setattr(PrivateUploadStore, 'save_reserved', reject)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, '/reports', headers=HEADERS, content=b'abc')
        assert entered.wait(5)
        try:
            assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
        finally:
            release.set()
        assert first.result().status_code == 422
        root = tmp_path / 'private'
        assert {p.name for p in root.iterdir()} == {'bundles', 'staging'}
        assert all(p.is_dir() and not p.is_symlink() and not list(p.iterdir()) for p in root.iterdir())


def test_free_space_lookup_failure_rejects_and_cleans(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    import app.main as main
    monkeypatch.setattr(main.os, 'fstatvfs', lambda _: (_ for _ in ()).throw(OSError(errno.EIO, 'failed')))
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
        root = tmp_path / 'private'
        assert {p.name for p in root.iterdir()} == {'bundles', 'staging'}
        assert all(p.is_dir() and not p.is_symlink() and not list(p.iterdir()) for p in root.iterdir())
