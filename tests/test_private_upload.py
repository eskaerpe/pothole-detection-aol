import io
import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from app.private_upload import PrivateUploadStore, UploadRejected


@pytest.mark.parametrize('mode', [0o777, 0o755, 0o710, 0o701, 0o1700])
def test_existing_insecure_directory_rejected_without_chmod(tmp_path, mode):
    root = tmp_path / 'private'
    root.mkdir(mode=mode)
    root.chmod(mode)
    with pytest.raises(ValueError, match='storage root'):
        PrivateUploadStore(root, max_bytes=1000)
    assert stat.S_IMODE(root.stat().st_mode) == mode


def test_existing_wrong_owner_rejected(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    original = Path.lstat

    def wrong_owner(path):
        result = original(path)
        values = list(result)
        values[4] = os.geteuid() + 1
        return os.stat_result(values)

    with patch.object(Path, 'lstat', wrong_owner):
        with pytest.raises(ValueError, match='storage root'):
            PrivateUploadStore(root, max_bytes=1000)


def test_secure_existing_and_new_directories(tmp_path):
    existing = tmp_path / 'existing'
    existing.mkdir(mode=0o700)
    PrivateUploadStore(existing, max_bytes=1000)
    created = tmp_path / 'created'
    PrivateUploadStore(created, max_bytes=1000)
    assert stat.S_IMODE(created.stat().st_mode) == 0o700


def test_symlink_root_rejected(tmp_path):
    target = tmp_path / 'target'
    target.mkdir(mode=0o700)
    link = tmp_path / 'link'
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='storage root'):
        PrivateUploadStore(link, max_bytes=1000)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / 'valid.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2', '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, timeout=15)
    return path.read_bytes()


def test_valid_upload_and_opaque_access(tmp_path, video):
    store = PrivateUploadStore(tmp_path / 'private', max_bytes=1_000_000)
    saved = []
    ref = store.save(io.BytesIO(video), lambda ref: saved.append(ref))
    assert saved == [ref]
    assert store.open(ref).read() == video
    assert not (tmp_path / 'private' / 'valid.mp4').exists()
    with pytest.raises(ValueError):
        store.open('../valid.mp4')


def test_invalid_oversized_and_partial_are_removed(tmp_path, video):
    store = PrivateUploadStore(tmp_path / 'private', max_bytes=len(video))
    for content in (b'not video', video + b'x', video[:len(video)//2]):
        with pytest.raises(UploadRejected):
            store.save(io.BytesIO(content), lambda _: pytest.fail('must not persist'))
    assert list(store.root.iterdir()) == []


def test_persistence_failure_removes_finalized_file(tmp_path, video):
    store = PrivateUploadStore(tmp_path / 'private', max_bytes=1_000_000)
    def fail(_):
        raise RuntimeError('db failure')
    with pytest.raises(RuntimeError):
        store.save(io.BytesIO(video), fail)
    assert list(store.root.iterdir()) == []


def test_broken_stream_is_cleaned(tmp_path):
    store = PrivateUploadStore(tmp_path / 'private', max_bytes=1000)
    class Broken:
        def read(self, _):
            raise OSError('disconnect')
    with pytest.raises(OSError):
        store.save(Broken(), lambda _: None)
    assert list(store.root.iterdir()) == []
