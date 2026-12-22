"""Single-process, fail-fast admission for public uploads."""

from contextlib import contextmanager
from threading import Lock


class UploadCapacityExceeded(Exception):
    """Upload admission is unavailable or its capacity is exhausted."""


class UploadCapacity:
    """Reserve worst-case disk space and an active slot until the upload ends.

    The usage callback must count all existing upload data, including temporary
    files. Reservations are deliberately counted in addition to current usage.
    This conservative double counting prevents partially written uploads from
    consuming space reserved for other requests.
    """

    def __init__(self, *, max_active, max_storage_bytes, reservation_bytes, used_bytes, free_bytes=None):
        if (any(type(value) is not int or value <= 0 for value in
                (max_active, max_storage_bytes, reservation_bytes))
                or reservation_bytes > max_storage_bytes or not callable(used_bytes)
                or (free_bytes is not None and not callable(free_bytes))):
            raise ValueError('invalid upload capacity configuration')
        self.max_active = max_active
        self.max_storage_bytes = max_storage_bytes
        self.reservation_bytes = reservation_bytes
        self.used_bytes = used_bytes
        self.free_bytes = free_bytes
        self._active = 0
        self._lock = Lock()

    @contextmanager
    def reserve(self):
        with self._lock:
            if self._active >= self.max_active:
                raise UploadCapacityExceeded('upload capacity exhausted')
            try:
                usage = self.used_bytes()
                free = self.free_bytes() if self.free_bytes is not None else None
            except Exception as exc:
                raise UploadCapacityExceeded('upload capacity unavailable') from exc
            if type(usage) is not int or usage < 0:
                raise UploadCapacityExceeded('upload capacity unavailable')
            if self.free_bytes is not None:
                if type(free) is not int or free < 0:
                    raise UploadCapacityExceeded('upload capacity unavailable')
                if free < (self._active + 1) * self.reservation_bytes:
                    raise UploadCapacityExceeded('upload capacity exhausted')
            if usage + (self._active + 1) * self.reservation_bytes > self.max_storage_bytes:
                raise UploadCapacityExceeded('upload capacity exhausted')
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
