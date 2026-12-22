import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest

from app.storage_quota import QuotaCoordinator, QuotaUnavailable


def make_quota(root, **kwargs):
    return QuotaCoordinator(root, max_bytes=kwargs.get('max_bytes', 100),
                            max_entries=kwargs.get('max_entries', 10))


def test_orphan_files_count_and_reservation_releases(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / 'orphan').write_bytes(b'x' * 70)
    with make_quota(tmp_path) as quota:
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(31):
                pass
        with pytest.raises(RuntimeError):
            with quota.reserve(30):
                raise RuntimeError('writer failed')
        with quota.reserve(30):
            pass


def test_concurrent_reservations_are_atomic(tmp_path):
    tmp_path.chmod(0o700)
    with make_quota(tmp_path) as quota:
        barrier = threading.Barrier(8)
        release = threading.Event()
        admitted = threading.Event()
        def attempt():
            barrier.wait()
            try:
                with quota.reserve(60):
                    admitted.set()
                    assert release.wait(10)
                    return True
            except QuotaUnavailable:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(attempt) for _ in range(8)]
            assert admitted.wait(10)
            completed = as_completed(futures, timeout=10)
            assert [next(completed).result() for _ in range(7)] == [False] * 7
            release.set()
            assert sum(f.result() for f in futures) == 1


def test_root_replacement_keeps_original_descriptor(tmp_path):
    root = tmp_path / 'root'
    root.mkdir(mode=0o700)
    (root / 'orphan').write_bytes(b'x' * 80)
    with make_quota(root) as quota:
        root.rename(tmp_path / 'original')
        root.mkdir(mode=0o700)
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(21):
                pass
        with quota.reserve(20) as fd:
            assert os.stat('orphan', dir_fd=fd).st_size == 80
            assert os.fstat(fd).st_ino == (tmp_path / 'original').stat().st_ino


@pytest.mark.parametrize('kind', ['symlink', 'directory', 'hardlink', 'too_many'])
def test_unsafe_or_unbounded_inventory_fails_closed(tmp_path, kind):
    tmp_path.chmod(0o700)
    if kind == 'symlink':
        (tmp_path / 'bad').symlink_to('missing')
    elif kind == 'directory':
        (tmp_path / 'bad').mkdir()
    elif kind == 'hardlink':
        (tmp_path / 'one').write_bytes(b'a')
        os.link(tmp_path / 'one', tmp_path / 'two')
    else:
        (tmp_path / 'one').touch()
        (tmp_path / 'two').touch()
    with make_quota(tmp_path, max_entries=1) as quota:
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass


def test_scan_failure_and_permission_change_fail_closed(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    with make_quota(tmp_path) as quota:
        with monkeypatch.context() as m:
            m.setattr(os, 'scandir', lambda fd: (_ for _ in ()).throw(OSError('scan failed')))
            with pytest.raises(QuotaUnavailable):
                with quota.reserve(1):
                    pass
        tmp_path.chmod(0o755)
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass


def test_entry_scan_bound_does_not_reserve_entry_slots(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / 'existing').touch()
    with make_quota(tmp_path, max_entries=1) as quota:
        with quota.reserve(1) as fd:
            new_fd = os.open('new', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
            os.close(new_fd)
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass


def test_close_during_reservation_keeps_borrowed_fd_until_release(tmp_path):
    tmp_path.chmod(0o700)
    quota = make_quota(tmp_path)
    with quota.reserve(1) as fd:
        quota.close()
        quota.close()
        assert os.fstat(fd).st_ino == tmp_path.stat().st_ino
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass
    with pytest.raises(OSError):
        os.fstat(fd)


def test_invalid_limits_and_closed_coordinator(tmp_path):
    tmp_path.chmod(0o700)
    with pytest.raises(ValueError):
        make_quota(tmp_path, max_entries=0)
    quota = make_quota(tmp_path)
    for value in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            with quota.reserve(value):
                pass
    quota.close()
    with pytest.raises(QuotaUnavailable):
        with quota.reserve(1):
            pass


def _nested_bundle(root, kind='staging', token='a' * 32, payload=b'x' * 40):
    bundle = root / kind / token
    bundle.mkdir(parents=True, mode=0o700)
    (bundle / ('b' * 64)).write_bytes(payload)
    return bundle


def test_approved_nested_bundle_layout_is_inventoried_once(tmp_path):
    tmp_path.chmod(0o700)
    _nested_bundle(tmp_path, 'staging', 'a' * 32, b'x' * 40)
    _nested_bundle(tmp_path, 'bundles', 'b' * 32, b'y' * 30)
    with make_quota(tmp_path, max_bytes=100, max_entries=20) as quota:
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(31):
                pass
        with quota.reserve(30):
            pass


def test_nested_bundle_rename_does_not_double_count(tmp_path):
    tmp_path.chmod(0o700)
    bundle = _nested_bundle(tmp_path, 'staging', 'a' * 32, b'x' * 40)
    with make_quota(tmp_path, max_bytes=100, max_entries=20) as quota:
        (tmp_path / 'bundles').mkdir(mode=0o700)
        bundle.rename(tmp_path / 'bundles' / ('a' * 32))
        with quota.reserve(60):
            pass
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(61):
                pass


@pytest.mark.parametrize('mutate', [
    'unknown_dir',
    'non_token_name',
    'symlinked_layout',
    'too_deep',
    'bundle_file_dir',
])
def test_nested_layout_rejects_unapproved_shapes(tmp_path, mutate):
    tmp_path.chmod(0o700)
    if mutate == 'unknown_dir':
        (tmp_path / 'other').mkdir()
        (tmp_path / 'other' / 'f').write_bytes(b'x')
    elif mutate == 'non_token_name':
        _nested_bundle(tmp_path, 'staging', 'not-a-token')
    elif mutate == 'symlinked_layout':
        outside = tmp_path / 'outside'
        outside.mkdir(mode=0o700)
        (tmp_path / 'staging').symlink_to(outside)
    elif mutate == 'too_deep':
        deep = _nested_bundle(tmp_path, 'bundles', 'a' * 32)
        (deep / 'deeper').mkdir()
    else:
        bundle = _nested_bundle(tmp_path, 'bundles', 'a' * 32)
        (bundle / 'nested').mkdir()
    with make_quota(tmp_path, max_bytes=1000, max_entries=20) as quota:
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass


def test_nested_inventory_respects_global_entry_limit(tmp_path):
    tmp_path.chmod(0o700)
    _nested_bundle(tmp_path, 'staging', 'a' * 32, b'x' * 1)
    _nested_bundle(tmp_path, 'bundles', 'b' * 32, b'y' * 1)
    with make_quota(tmp_path, max_bytes=100, max_entries=4) as quota:
        with pytest.raises(QuotaUnavailable):
            with quota.reserve(1):
                pass
