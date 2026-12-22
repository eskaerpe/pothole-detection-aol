import io
import os

import pytest

from app.private_upload import PrivateUploadStore
from app.storage_quota import QuotaCoordinator, StorageRuntime


def test_upload_rejects_quota_for_different_private_root(tmp_path, monkeypatch):
    upload_root = tmp_path / 'uploads'
    quota_root = tmp_path / 'other'
    upload_root.mkdir(mode=0o700)
    quota_root.mkdir(mode=0o700)
    with QuotaCoordinator(quota_root, max_bytes=50, max_entries=10) as quota:
        store = PrivateUploadStore(upload_root, max_bytes=10, quota=quota)
        monkeypatch.setattr(store, '_validate', lambda path: None)
        persisted = []
        with pytest.raises(ValueError, match='quota root does not match upload root'):
            store.save(io.BytesIO(b'video'), persisted.append)
        assert persisted == []
        assert list(upload_root.iterdir()) == []
        assert list(quota_root.iterdir()) == []
        with pytest.raises(ValueError, match='quota root does not match upload root'):
            store.open('a' * 64)


def test_runtime_upload_uses_pinned_root_after_path_replaced(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    root.mkdir(mode=0o700)
    moved = tmp_path / 'moved'
    with StorageRuntime(root, max_storage_bytes=50, max_entries=10,
                        max_upload_bytes=10, max_evidence_bytes=10) as runtime:
        monkeypatch.setattr(runtime.upload, '_validate', lambda path: None)
        root.rename(moved)
        root.mkdir(mode=0o700)
        ref = runtime.upload.save(io.BytesIO(b'video'), lambda ref: None)
        assert (moved / ref).read_bytes() == b'video'
        assert not (root / ref).exists()
        with runtime.upload.open(ref) as source:
            assert source.read() == b'video'


def test_runtime_upload_failed_persist_releases_reservation(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    with StorageRuntime(tmp_path, max_storage_bytes=10, max_entries=10,
                        max_upload_bytes=10, max_evidence_bytes=10) as runtime:
        monkeypatch.setattr(runtime.upload, '_validate', lambda path: None)
        def fail(ref):
            raise RuntimeError('database failure')
        with pytest.raises(RuntimeError):
            runtime.upload.save(io.BytesIO(b'video'), fail)
        assert {entry.name for entry in tmp_path.iterdir()} == {'bundles', 'staging'}
        for name in ('bundles', 'staging'):
            directory = tmp_path / name
            assert directory.is_dir() and not directory.is_symlink()
            assert list(directory.iterdir()) == []
        assert runtime.evidence.save(b'1234567890')
