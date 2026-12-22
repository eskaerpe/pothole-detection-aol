"""Single-process, conservative quota admission for one private flat directory.

All writers must use the same coordinator and write only through the yielded
root descriptor, stay within their reservation, and finish writing before
release.

Coordination boundaries (distinct mechanisms):
- Advisory lock: ``fcntl.flock(LOCK_EX | LOCK_NB)`` on the storage root blocks
  a second cooperating ``QuotaCoordinator`` process from opening the same root;
  it does not restrain non-cooperating external writers.
- Logical reservation: ``_reserved`` tracks in-process worst-case byte budgets
  conservatively even when bytes already appear on disk; it is not an OS
  physical block reservation.
- Free-space check: writers (upload/evidence stores) separately snapshot
  ``os.fstatvfs`` before allocation; this is a point-in-time check, not a
  filesystem reservation.

``max_entries`` only bounds each inventory scan: it is not an entry quota and
does not reserve slots for new files. If a writer exceeds that bound, subsequent
admissions fail until inventory is within it.

The yielded descriptor is borrowed: the writer must not close it, and it is
closed on reservation exit. Closing the coordinator prevents new reservations
but does not cancel existing ones; their descriptors remain usable until exit.
External mutations and writers that bypass the coordinator are unsupported.
StorageRuntime wires its upload and evidence stores to one coordinator; the HTTP
application owns one runtime per lifespan. Standalone stores and other
processes do not automatically participate.
"""

from contextlib import contextmanager
import os
import re
import stat
import fcntl
from threading import Lock

# Attempt-scoped evidence bundles live under these two approved directories;
# each attempt bundle is named by an opaque 32-character lowercase hex token.
_BUNDLE_LAYOUT = frozenset({'staging', 'bundles'})
_BUNDLE_TOKEN = re.compile(r'[0-9a-f]{32}')


class QuotaUnavailable(RuntimeError):
    pass


class QuotaCoordinator:
    def __init__(self, root, *, max_bytes, max_entries):
        if any(type(value) is not int or value <= 0 for value in (max_bytes, max_entries)):
            raise ValueError('positive integer limits required')
        if not all(hasattr(os, name) for name in ('O_DIRECTORY', 'O_NOFOLLOW', 'geteuid')):
            raise RuntimeError('POSIX directory descriptor support required')
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self._lock = Lock()
        self._reserved = 0
        self._root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._check_root()
            try:
                fcntl.flock(self._root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise QuotaUnavailable('storage root lock unavailable') from exc
        except BaseException:
            os.close(self._root_fd)
            self._root_fd = None
            raise

    def _check_root(self):
        if self._root_fd is None:
            raise QuotaUnavailable('quota coordinator closed')
        info = os.fstat(self._root_fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise QuotaUnavailable('private storage root unavailable')

    def _usage(self):
        return self._scan(self._root_fd, [0], 0)

    def _scan(self, dir_fd, budget, depth):
        """Bounded inventory of the approved layout.

        Depth 0 is the private root (flat legacy files plus the approved
        ``staging``/``bundles`` directories). Depth 1 holds attempt-bundle
        directories named by an opaque token. Depth 2 holds ordinary files.
        Anything else fails closed. Directory entries contribute no bytes, so a
        bundle rename moves bytes without double counting.
        """
        total = 0
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                budget[0] += 1
                if budget[0] > self.max_entries:
                    raise QuotaUnavailable('storage inventory exceeds entry limit')
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and depth < 2 and (
                        (depth == 0 and entry.name in _BUNDLE_LAYOUT)
                        or (depth == 1 and _BUNDLE_TOKEN.fullmatch(entry.name))):
                    try:
                        child = os.open(entry.name,
                                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                        dir_fd=dir_fd)
                    except OSError as exc:
                        raise QuotaUnavailable('unsafe storage entry') from exc
                    try:
                        total += self._scan(child, budget, depth + 1)
                    finally:
                        os.close(child)
                    if total > self.max_bytes:
                        raise QuotaUnavailable('storage quota exhausted')
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise QuotaUnavailable('unsafe storage entry')
                total += info.st_size
                if total > self.max_bytes:
                    raise QuotaUnavailable('storage quota exhausted')
        return total

    @contextmanager
    def publication(self):
        """Exclude inventory scans during multi-step file publication."""
        with self._lock:
            yield

    @contextmanager
    def reserve(self, size):
        if type(size) is not int or size <= 0:
            raise ValueError('positive integer reservation required')
        with self._lock:
            if self._root_fd is None:
                raise QuotaUnavailable('quota coordinator closed')
            try:
                self._check_root()
                used = self._usage()
                if used + self._reserved + size > self.max_bytes:
                    raise QuotaUnavailable('storage quota exhausted')
                fd = os.dup(self._root_fd)
            except OSError as exc:
                raise QuotaUnavailable('storage inventory unavailable') from exc
            self._reserved += size
        try:
            yield fd
        finally:
            try:
                os.close(fd)
            finally:
                with self._lock:
                    self._reserved -= size

    def close(self):
        with self._lock:
            if self._root_fd is not None:
                os.close(self._root_fd)
                self._root_fd = None

    @contextmanager
    def open_root(self):
        with self._lock:
            self._check_root()
            fd = os.dup(self._root_fd)
        try:
            yield fd
        finally:
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class StorageRuntime:
    """Own the one coordinator shared by upload and evidence writers."""

    def __init__(self, root, *, max_storage_bytes, max_entries,
                 max_upload_bytes, max_evidence_bytes):
        from app.attempt_publication import ensure_layout
        from app.private_upload import PrivateUploadStore
        from app.private_evidence import PrivateEvidenceStore

        self.quota = QuotaCoordinator(root, max_bytes=max_storage_bytes, max_entries=max_entries)
        try:
            self.upload = PrivateUploadStore(root, max_bytes=max_upload_bytes, quota=self.quota)
            self.evidence = PrivateEvidenceStore(root, max_bytes=max_evidence_bytes, quota=self.quota)
            ensure_layout(root)
        except BaseException:
            self.quota.close()
            raise

    def close(self):
        self.evidence.close()
        self.quota.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
