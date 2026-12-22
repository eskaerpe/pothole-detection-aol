import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.upload_capacity import UploadCapacity, UploadCapacityExceeded


def test_rejects_when_slots_or_storage_are_exhausted_and_releases():
    usage = [0]
    capacity = UploadCapacity(max_active=2, max_storage_bytes=100, reservation_bytes=40,
                              used_bytes=lambda: usage[0])
    with capacity.reserve():
        with capacity.reserve():
            with pytest.raises(UploadCapacityExceeded):
                with capacity.reserve():
                    pass
        usage[0] = 70
        with pytest.raises(UploadCapacityExceeded):
            with capacity.reserve():
                pass
    usage[0] = 0
    with capacity.reserve():
        pass


def test_releases_on_error_and_usage_failure_fails_closed():
    def broken():
        raise OSError('unavailable')
    capacity = UploadCapacity(max_active=1, max_storage_bytes=100, reservation_bytes=50,
                              used_bytes=broken)
    with pytest.raises(UploadCapacityExceeded):
        with capacity.reserve():
            pass
    capacity.used_bytes = lambda: 0
    with pytest.raises(RuntimeError):
        with capacity.reserve():
            raise RuntimeError('upload failed')
    with capacity.reserve():
        pass


def test_concurrent_admission_is_atomic():
    capacity = UploadCapacity(max_active=1, max_storage_bytes=100, reservation_bytes=50,
                              used_bytes=lambda: 0)
    barrier = threading.Barrier(8)
    release = threading.Event()
    admitted = threading.Event()

    def attempt():
        barrier.wait()
        try:
            with capacity.reserve():
                admitted.set()
                assert release.wait(15)
                return True
        except UploadCapacityExceeded:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(attempt) for _ in range(8)]
        assert admitted.wait(5)
        from concurrent.futures import wait
        done, pending = wait(futures, timeout=5)
        assert len(done) == 7 and len(pending) == 1
        assert all(not f.result() for f in done)
        release.set()
        assert sum(f.result(timeout=5) for f in futures) == 1


@pytest.mark.parametrize('kwargs', [
    {'max_active': 0, 'max_storage_bytes': 100, 'reservation_bytes': 10},
    {'max_active': 1, 'max_storage_bytes': 10, 'reservation_bytes': 11},
    {'max_active': True, 'max_storage_bytes': 100, 'reservation_bytes': 10},
])
def test_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        UploadCapacity(**kwargs, used_bytes=lambda: 0)


@pytest.mark.parametrize('usage', [-1, True, 1.5, None])
def test_invalid_usage_fails_closed(usage):
    capacity = UploadCapacity(max_active=1, max_storage_bytes=100, reservation_bytes=10,
                              used_bytes=lambda: usage)
    with pytest.raises(UploadCapacityExceeded):
        with capacity.reserve():
            pass
