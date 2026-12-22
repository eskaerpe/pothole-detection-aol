"""Private local byte storage, not an authorization layer.

Callers must authorize access, validate content and maintain durable references.
The root must be trusted and private on a POSIX filesystem. max_bytes limits
one object. Optional quota admission requires all writers to share the same
coordinator. This is not a multi-process production quota boundary.
Concurrent mutation of the directory by other actors is unsupported.
"""

import errno
import os
from pathlib import Path
import re
import secrets
import stat
from threading import Lock

from app.storage_quota import QuotaUnavailable


class PrivateEvidenceStore:
    def __init__(self, root, *, max_bytes, quota=None):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError('positive byte limit required')
        if not all(hasattr(os, flag) for flag in ('O_NOFOLLOW', 'O_DIRECTORY', 'O_NONBLOCK', 'geteuid')):
            raise RuntimeError('POSIX private storage support required')
        self.root = Path(root)
        self.max_bytes = max_bytes
        self._quota = quota
        self._lock = Lock()
        self._root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._check_root(self._root_fd)
        except BaseException:
            os.close(self._root_fd)
            self._root_fd = None
            raise

    @staticmethod
    def _check_root(fd):
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('storage root must be owned and mode 0700')

    def _open_root(self):
        with self._lock:
            if self._root_fd is None:
                raise ValueError('storage is closed')
            fd = os.dup(self._root_fd)
        try:
            self._check_root(fd)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def close(self):
        with self._lock:
            if self._root_fd is not None:
                os.close(self._root_fd)
                self._root_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _check_free_space(self, root, required):
        try:
            info = os.fstatvfs(root)
        except OSError as exc:
            if self._quota is not None:
                raise QuotaUnavailable('storage capacity unavailable') from exc
            raise
        if info.f_bavail * info.f_frsize < required:
            if self._quota is not None:
                raise QuotaUnavailable('storage free space exhausted')
            raise OSError(errno.ENOSPC, 'storage free space exhausted')

    def save(self, data):
        if type(data) is not bytes or not 0 < len(data) <= self.max_bytes:
            raise ValueError('nonempty bounded bytes required')
        if self._quota is not None:
            with self._quota.reserve(len(data)) as quota_root:
                root = self._open_root()
                try:
                    expected = os.fstat(root)
                    actual = os.fstat(quota_root)
                    if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
                        raise ValueError('quota root does not match evidence root')
                finally:
                    os.close(root)
                self._check_free_space(quota_root, len(data))
                return self._save(data, os.dup(quota_root))
        root = self._open_root()
        try:
            self._check_free_space(root, len(data))
        except BaseException:
            os.close(root)
            raise
        return self._save(data, root)

    def _save(self, data, root):
        ref = None
        fd = None
        try:
            ref = secrets.token_hex(32)
            fd = os.open(ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError('storage filesystem does not enforce private file mode')
            remaining = memoryview(data)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError('short evidence write')
                remaining = remaining[written:]
            os.fsync(fd)
            os.fsync(root)
            return ref
        except BaseException:
            if fd is not None and ref is not None:
                try:
                    original = os.fstat(fd)
                    current = os.stat(ref, dir_fd=root, follow_symlinks=False)
                    if (original.st_dev, original.st_ino) == (current.st_dev, current.st_ino):
                        os.unlink(ref, dir_fd=root)
                except OSError:
                    pass
            raise
        finally:
            if fd is not None:
                os.close(fd)
            os.close(root)

    def verify(self, ref):
        """Verify an opaque evidence reference exists as a bounded private regular file."""
        if not isinstance(ref, str) or not re.fullmatch(r'[0-9a-f]{64}', ref):
            raise ValueError('invalid evidence reference')
        root = self._open_root()
        try:
            fd = os.open(ref, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                        info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or
                        info.st_size <= 0 or info.st_size > self.max_bytes):
                    raise ValueError('invalid private evidence file')
                return info.st_size
            finally:
                os.close(fd)
        finally:
            os.close(root)

    def read(self, ref):
        if not isinstance(ref, str) or not re.fullmatch(r'[0-9a-f]{64}', ref):
            raise ValueError('invalid evidence reference')
        root = self._open_root()
        try:
            fd = os.open(ref, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                        info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or
                        info.st_size > self.max_bytes):
                    raise ValueError('invalid private evidence file')
                with os.fdopen(fd, 'rb', closefd=False) as source:
                    data = source.read(self.max_bytes + 1)
                if not data or len(data) > self.max_bytes:
                    raise ValueError('invalid evidence size')
                return data
            finally:
                os.close(fd)
        finally:
            os.close(root)
