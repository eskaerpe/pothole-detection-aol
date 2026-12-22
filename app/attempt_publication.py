"""Attempt-scoped evidence bundles: staging, sealed manifest, no-replace publish.

Publication contract implemented here:

1. Every attempt writes into an opaque, attempt-bound staging directory under
   the private storage root (``staging/<token>``), created exclusively with
   mode ``0700`` and opened ``O_NOFOLLOW``/``O_DIRECTORY``. No path component is
   taken from untrusted input.
2. Evidence files are written with ``O_CREAT|O_EXCL|O_NOFOLLOW``, mode
   ``0600``, fsynced, and recorded in a canonical JSON manifest that is written
   last and fsynced together with the staging directory.
3. The sealed manifest is the single source of truth for committed byte lengths
   and SHA-256 digests. Readers verify the exact bytes they serve against it.
4. Finalization renames ``staging/<token>`` to ``bundles/<token>`` with
   ``RENAME_NOREPLACE`` semantics, then fsyncs the new bundle directory and the
   affected parents. An existing target is never overwritten; when the
   no-replace primitive is unavailable the writer fails closed and leaves the
   staging directory untouched for inspection.
5. Quota is reserved before every write, including the bounded manifest
   metadata, and released on every failure path.

Nothing here deletes evidence. Unfinalized staging directories and unreferenced
final bundles are reported by reconciliation, never removed automatically.
"""

from contextlib import contextmanager
import ctypes
import errno
import hashlib
import json
import os
import re
import stat

from dataclasses import dataclass
from app.storage_quota import QuotaUnavailable

MANIFEST_NAME = 'manifest.json'
MANIFEST_VERSION = 1
MAX_MANIFEST_BYTES = 65_536
STAGING_DIR = 'staging'
BUNDLES_DIR = 'bundles'

_TOKEN_DOMAIN = b'pothole-attempt-bundle-v1\x00'
_MAX_ATTEMPT_ID_BYTES = 200

_FILE_ID = re.compile(r'[0-9a-f]{64}')
_DIGEST = re.compile(r'[0-9a-f]{64}')
_TOKEN = re.compile(r'[0-9a-f]{32}')

_RENAME_NOREPLACE = 1
_UNSUPPORTED_ERRNOS = frozenset(
    value for value in (getattr(errno, 'ENOSYS', None), getattr(errno, 'EINVAL', None),
                        getattr(errno, 'ENOTSUP', None), getattr(errno, 'EOPNOTSUPP', None))
    if value is not None)


class PublicationError(RuntimeError):
    """A publication invariant was violated; nothing may be claimed ready."""


class PublicationUnsupported(PublicationError):
    """The platform lacks a primitive this contract requires; fail closed."""


def _validate_attempt_id(attempt_id):
    if type(attempt_id) is not str or not attempt_id:
        raise PublicationError('invalid attempt identity')
    try:
        raw = attempt_id.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise PublicationError('invalid attempt identity') from exc
    if len(raw) > _MAX_ATTEMPT_ID_BYTES:
        raise PublicationError('invalid attempt identity')
    return attempt_id


def bundle_token(attempt_id):
    """Opaque, stable, attempt-bound directory name."""
    raw = _validate_attempt_id(attempt_id).encode('utf-8')
    return hashlib.sha256(_TOKEN_DOMAIN + raw).hexdigest()[:32]


@dataclass(frozen=True)
class ManifestFile:
    file_id: str
    byte_length: int
    sha256: str
    frame_index: int = 0

    def __post_init__(self):
        if type(self.file_id) is not str or not _FILE_ID.fullmatch(self.file_id):
            raise PublicationError('invalid evidence file identity')
        if type(self.byte_length) is not int or self.byte_length <= 0:
            raise PublicationError('invalid evidence file length')
        if type(self.sha256) is not str or not _DIGEST.fullmatch(self.sha256):
            raise PublicationError('invalid evidence digest')
        if type(self.frame_index) is not int or self.frame_index < 0:
            raise PublicationError('invalid evidence frame index')


@dataclass(frozen=True)
class AttemptManifest:
    attempt_id: str
    files: tuple

    def __post_init__(self):
        _validate_attempt_id(self.attempt_id)
        if type(self.files) is not tuple:
            raise PublicationError('manifest files must be a tuple')
        seen = set()
        for entry in self.files:
            if not isinstance(entry, ManifestFile):
                raise PublicationError('invalid manifest entry')
            if entry.file_id in seen:
                raise PublicationError('duplicate manifest entry')
            seen.add(entry.file_id)

    def to_bytes(self):
        payload = {
            'attempt_id': self.attempt_id,
            'version': MANIFEST_VERSION,
            'files': [
                {'file_id': entry.file_id, 'byte_length': entry.byte_length,
                 'sha256': entry.sha256, 'frame_index': entry.frame_index}
                for entry in self.files
            ],
        }
        return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=True).encode('ascii')

    @property
    def digest(self):
        return hashlib.sha256(self.to_bytes()).hexdigest()

    def by_id(self, file_id):
        for entry in self.files:
            if entry.file_id == file_id:
                return entry
        raise PublicationError('evidence file not in manifest')

    @classmethod
    def parse(cls, data, *, expected_attempt_id=None):
        if type(data) is not bytes or not data:
            raise PublicationError('invalid manifest bytes')
        if len(data) > MAX_MANIFEST_BYTES:
            raise PublicationError('manifest exceeds byte limit')
        try:
            document = json.loads(data.decode('ascii'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PublicationError('invalid manifest encoding') from exc
        if not isinstance(document, dict) or set(document) != {'attempt_id', 'version', 'files'}:
            raise PublicationError('invalid manifest document')
        if type(document['version']) is not int or document['version'] != MANIFEST_VERSION:
            raise PublicationError('unsupported manifest version')
        if type(document['files']) is not list:
            raise PublicationError('invalid manifest document')
        entries = []
        for raw in document['files']:
            if not isinstance(raw, dict) or set(raw) != {
                    'file_id', 'byte_length', 'sha256', 'frame_index'}:
                raise PublicationError('invalid manifest entry')
            entries.append(ManifestFile(raw['file_id'], raw['byte_length'],
                                        raw['sha256'], raw['frame_index']))
        manifest = cls(document['attempt_id'], tuple(entries))
        if manifest.to_bytes() != data:
            raise PublicationError('noncanonical manifest encoding')
        if expected_attempt_id is not None and manifest.attempt_id != expected_attempt_id:
            raise PublicationError('manifest identity mismatch')
        return manifest


def _require_posix_primitives():
    for name in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK', 'geteuid'):
        if not hasattr(os, name):
            raise PublicationUnsupported('POSIX directory descriptor support required')


def _open_private_dir(name, dir_fd=None):
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError as exc:
        raise PublicationError('private storage directory unavailable') from exc


def _check_private_dir(fd):
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PublicationError('private storage directory unavailable')


def _open_private_root(root):
    fd = _open_private_dir(root)
    try:
        _check_private_dir(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_layout_dir(parent_fd, name):
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    except OSError as exc:
        raise PublicationError('private storage directory unavailable') from exc
    fd = _open_private_dir(name, dir_fd=parent_fd)
    try:
        _check_private_dir(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def ensure_layout(root):
    """Create the private bundle layout directories ahead of first use.

    Reconciliation runs at startup and must observe a deterministic layout, so
    the staging and bundle directories exist as soon as storage is composed
    instead of appearing lazily with the first writer.
    """
    _require_posix_primitives()
    root_fd = _open_private_root(root)
    try:
        for name in (STAGING_DIR, BUNDLES_DIR):
            os.close(_open_layout_dir(root_fd, name))
    finally:
        os.close(root_fd)


def _libc():
    try:
        return ctypes.CDLL(None, use_errno=True)
    except OSError as exc:  # pragma: no cover - libc always loadable on POSIX
        raise PublicationUnsupported('no-replace directory rename unsupported') from exc


def _rename_noreplace(src_dir_fd, src_name, dst_dir_fd, dst_name):
    """Atomic rename that never replaces an existing destination."""
    function = getattr(_libc(), 'renameat2', None)
    if function is None:
        raise PublicationUnsupported('no-replace directory rename unsupported')
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                         ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    result = function(src_dir_fd, os.fsencode(src_name), dst_dir_fd,
                      os.fsencode(dst_name), _RENAME_NOREPLACE)
    if result == 0:
        return
    code = ctypes.get_errno()
    if code in _UNSUPPORTED_ERRNOS:
        raise PublicationUnsupported('no-replace directory rename unsupported')
    if code in (errno.EEXIST, errno.ENOTEMPTY):
        raise PublicationError('publication target already exists')
    raise PublicationError('publication rename failed')


def _write_all(fd, data):
    written = 0
    while written < len(data):
        count = os.write(fd, data[written:])
        if count <= 0:
            raise PublicationError('short evidence write')
        written += count


def _check_private_file(fd, expected_length=None):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise PublicationError('invalid private evidence file')
    if expected_length is not None and info.st_size != expected_length:
        raise PublicationError('invalid evidence size')
    return info


def _write_private_file(dir_fd, name, data):
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=dir_fd)
    except OSError as exc:
        raise PublicationError('evidence target unavailable') from exc
    try:
        _write_all(fd, data)
        _check_private_file(fd, expected_length=len(data))
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_private_file(dir_fd, name, *, expected_length, max_bytes):
    if expected_length > max_bytes:
        raise PublicationError('evidence exceeds byte limit')
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as exc:
        raise PublicationError('evidence file unavailable') from exc
    try:
        _check_private_file(fd, expected_length=expected_length)
        chunks = []
        remaining = expected_length
        while remaining:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                raise PublicationError('short evidence read')
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)
    finally:
        os.close(fd)


def _read_verified(dir_fd, entry, max_bytes):
    data = _read_private_file(dir_fd, entry.file_id,
                              expected_length=entry.byte_length, max_bytes=max_bytes)
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        raise PublicationError('evidence digest mismatch')
    return data


class AttemptBundleWriter:
    """Write one attempt's evidence into a sealed, atomically published bundle."""

    def __init__(self, root, attempt_id, *, max_bytes, quota=None):
        _require_posix_primitives()
        if type(max_bytes) is not int or max_bytes <= 0:
            raise PublicationError('positive byte limit required')
        self._attempt_id = _validate_attempt_id(attempt_id)
        self._max_bytes = max_bytes
        self._quota = quota
        self._token = bundle_token(attempt_id)
        self._files = {}
        self._sealed = None
        self._storage_dir = None
        self._renamed = False
        self._closed = False
        self._staging_fd = None
        self._bundles_fd = None
        self._root_fd = _open_private_root(root)
        try:
            self._staging_parent = _open_layout_dir(self._root_fd, STAGING_DIR)
            self._bundles_fd = _open_layout_dir(self._root_fd, BUNDLES_DIR)
            try:
                os.mkdir(self._token, 0o700, dir_fd=self._staging_parent)
            except FileExistsError as exc:
                raise PublicationError('staging directory already exists') from exc
            except OSError as exc:
                raise PublicationError('staging directory unavailable') from exc
            self._staging_fd = _open_private_dir(self._token, dir_fd=self._staging_parent)
            _check_private_dir(self._staging_fd)
        except BaseException:
            self.close()
            raise

    # Lifecycle

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        for name in ('_staging_fd', '_staging_parent', '_bundles_fd', '_root_fd'):
            fd = getattr(self, name, None)
            if fd is not None:
                setattr(self, name, None)
                try:
                    os.close(fd)
                except OSError:
                    pass

    def discard(self):
        """Remove an unsealed staging directory; a finalized bundle is never touched.

        An aborted writer owns its staging directory exclusively (it was created
        with ``mkdir`` under ``staging/``), so removing it releases quota without
        touching any evidence a reader could observe.
        """
        if self._closed:
            return
        if self._renamed:
            return
        staging_fd = self._staging_fd
        parent_fd = self._staging_parent
        if staging_fd is None or parent_fd is None:
            return
        try:
            for name in os.listdir(staging_fd):
                try:
                    os.unlink(name, dir_fd=staging_fd)
                except OSError:
                    pass
            os.close(staging_fd)
            self._staging_fd = None
            os.rmdir(self._token, dir_fd=parent_fd)
        except OSError:
            pass

    def _require_open(self):
        if self._closed:
            raise PublicationError('publication writer closed')

    @contextmanager
    def _reservation(self, size):
        if self._quota is None:
            self._check_free_space(size)
            yield
        else:
            with self._quota.reserve(size):
                self._check_free_space(size)
                yield

    def _check_free_space(self, required):
        try:
            info = os.fstatvfs(self._staging_fd)
        except OSError as exc:
            if self._quota is not None:
                raise QuotaUnavailable('storage capacity unavailable') from exc
            raise
        if info.f_bavail * info.f_frsize < required:
            if self._quota is not None:
                raise QuotaUnavailable('storage free space exhausted')
            raise OSError(errno.ENOSPC, 'storage free space exhausted')

    # Writes

    def add_frame(self, data, *, frame_index=0):
        self._require_open()
        if self._sealed is not None:
            raise PublicationError('bundle already sealed')
        if type(data) is not bytes or not data:
            raise PublicationError('nonempty bounded bytes required')
        if len(data) > self._max_bytes:
            raise PublicationError('evidence frame exceeds byte limit')
        if type(frame_index) is not int or frame_index < 0:
            raise PublicationError('invalid frame index')
        if any(item.frame_index == frame_index for item in self._files.values()):
            raise PublicationError('duplicate frame index')
        digest = hashlib.sha256(data).hexdigest()
        file_id = hashlib.sha256(
            b'pothole-frame-v2\x00' + self._attempt_id.encode('utf-8') + b'\x00'
            + str(frame_index).encode('ascii') + b'\x00' + data
        ).hexdigest()
        entry = ManifestFile(file_id, len(data), digest, frame_index)
        with self._reservation(len(data)):
            if file_id in self._files:
                raise PublicationError('duplicate evidence target')
            _write_private_file(self._staging_fd, file_id, data)
            self._files[file_id] = entry
        return file_id

    def seal(self):
        self._require_open()
        if self._sealed is not None:
            raise PublicationError('bundle already sealed')
        manifest = AttemptManifest(self._attempt_id, tuple(self._files.values()))
        data = manifest.to_bytes()
        with self._reservation(len(data)):
            _write_private_file(self._staging_fd, MANIFEST_NAME, data)
        os.fsync(self._staging_fd)
        self._sealed = manifest
        return manifest

    def finalize(self):
        self._require_open()
        if self._sealed is None:
            raise PublicationError('bundle not sealed')
        if self._renamed:
            raise PublicationError('bundle already renamed')
        if self._quota is None:
            self._finalize()
        else:
            with self._quota.publication():
                self._finalize()
        return self._storage_dir

    def _finalize(self):
        _rename_noreplace(self._staging_parent, self._token, self._bundles_fd, self._token)
        self._renamed = True
        final_fd = _open_private_dir(self._token, dir_fd=self._bundles_fd)
        try:
            os.fsync(final_fd)
        finally:
            os.close(final_fd)
        os.fsync(self._staging_parent)
        os.fsync(self._bundles_fd)
        os.fsync(self._root_fd)
        self._storage_dir = self._token

    # Reads

    def read(self, file_id):
        self._require_open()
        if self._sealed is None:
            raise PublicationError('bundle not sealed')
        entry = self._sealed.by_id(file_id)
        if self._storage_dir is None:
            return _read_verified(self._staging_fd, entry, self._max_bytes)
        dir_fd = _open_private_dir(self._storage_dir, dir_fd=self._bundles_fd)
        try:
            return _read_verified(dir_fd, entry, self._max_bytes)
        finally:
            os.close(dir_fd)

    @property
    def manifest(self):
        return self._sealed

    @property
    def storage_dir(self):
        return self._storage_dir


class BundleReader:
    """Read committed bundle bytes, verifying them against the sealed manifest."""

    def __init__(self, root, storage_dir, *, max_bytes):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise PublicationError('positive byte limit required')
        self._max_bytes = max_bytes
        self._root_fd = _open_private_root(root)
        self._bundles_fd = None
        self._dir_fd = None
        try:
            if type(storage_dir) is not str or not _TOKEN.fullmatch(storage_dir):
                raise PublicationError('invalid bundle reference')
            self._bundles_fd = _open_layout_dir(self._root_fd, BUNDLES_DIR)
            try:
                self._dir_fd = os.open(storage_dir,
                                       os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                       dir_fd=self._bundles_fd)
            except OSError as exc:
                raise PublicationError('bundle unavailable') from exc
            self._manifest = self._load_manifest()
        except BaseException:
            self.close()
            raise

    def _load_manifest(self):
        try:
            fd = os.open(MANIFEST_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=self._dir_fd)
        except OSError as exc:
            raise PublicationError('manifest unavailable') from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise PublicationError('invalid manifest file')
            if info.st_size <= 0 or info.st_size > MAX_MANIFEST_BYTES:
                raise PublicationError('invalid manifest size')
            data = os.read(fd, MAX_MANIFEST_BYTES + 1)
        finally:
            os.close(fd)
        return AttemptManifest.parse(data)

    @property
    def manifest(self):
        return self._manifest

    def read(self, file_id, *, byte_length, sha256):
        if type(file_id) is not str or not _FILE_ID.fullmatch(file_id):
            raise PublicationError('invalid evidence reference')
        entry = self._manifest.by_id(file_id)
        if entry.byte_length != byte_length or entry.sha256 != sha256:
            raise PublicationError('manifest mismatch')
        return _read_verified(self._dir_fd, entry, self._max_bytes)

    def read_all(self):
        """Read and verify every committed file; returns ``{file_id: bytes}``."""
        return {entry.file_id: _read_verified(self._dir_fd, entry, self._max_bytes)
                for entry in self._manifest.files}

    def close(self):
        for name in ('_dir_fd', '_bundles_fd', '_root_fd'):
            fd = getattr(self, name, None)
            if fd is not None:
                setattr(self, name, None)
                try:
                    os.close(fd)
                except OSError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
