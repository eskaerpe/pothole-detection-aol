"""Read-only inventory and integrity reconciliation for private uploads and evidence.

Run only as a trusted storage administrator or during exclusive worker startup.
Results contain private opaque keys. Never deletes files or alters consent/review
decisions automatically.
"""

import os
from pathlib import Path
import re
import sqlite3
import stat

from app.attempt_publication import BundleReader, PublicationError


_FINAL = re.compile(r'[0-9a-f]{64}\Z')
_TEMP = re.compile(r'\.(?:upload|incoming)-[a-z0-9_]{8}\Z')
_PPM_HEADER = re.compile(rb'^P6\n(\d+) (\d+)\n255\n')


def verify_ppm_bytes(data: bytes) -> bool:
    """Validate strict P6 PPM header and exact width * height * 3 RGB payload length."""
    if not isinstance(data, bytes):
        return False
    match = _PPM_HEADER.match(data)
    if not match:
        return False
    dimensions = [part.lstrip(b'0') for part in match.groups()]
    if any(not part or len(part) > len(str(len(data))) for part in dimensions):
        return False
    width, height = map(int, dimensions)
    if width <= 0 or height <= 0:
        return False
    return len(data) == match.end() + (width * height * 3)


def _check_evidence_file(root_fd: int, name: str, *, max_bytes: int | None = None, check_ppm: bool = True) -> str:
    """Return 'ok', 'missing', or 'corrupt' for an evidence reference."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return 'corrupt'
    try:
        info = os.fstat(fd)
        if (not hasattr(os, 'geteuid') or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size <= 0):
            return 'corrupt'
        if max_bytes is not None and info.st_size > max_bytes:
            return 'corrupt'
        if check_ppm:
            limit = info.st_size if max_bytes is None else max_bytes
            with os.fdopen(fd, 'rb', closefd=False) as handle:
                data = handle.read(limit + 1)
            if len(data) != info.st_size or not verify_ppm_bytes(data):
                return 'corrupt'
        return 'ok'
    except OSError:
        return 'corrupt'
    finally:
        os.close(fd)


def _scan_storage(root, database, *, include_evidence, max_evidence_bytes=None, check_ppm=True):
    root = Path(root)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        info = os.fstat(fd)
        if (not hasattr(os, 'geteuid') or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('storage root must be an owned private directory with mode 0700')
        uri = Path(database).absolute().as_uri() + '?mode=ro'
        with sqlite3.connect(uri, uri=True) as conn:
            conn.execute('BEGIN')
            upload_refs = {row[0] for row in conn.execute(
                'SELECT video_storage_key FROM reports WHERE video_storage_key IS NOT NULL'
            ) if isinstance(row[0], str) and _FINAL.fullmatch(row[0])}
            evidence_refs = set()
            bundle_files = {}
            if include_evidence:
                evidence_refs.update(
                    row[0] for row in conn.execute('SELECT evidence_ref FROM detection_evidence')
                    if isinstance(row[0], str) and _FINAL.fullmatch(row[0])
                )
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempt_evidence'"
                ).fetchone():
                    evidence_refs.update(
                        row[0] for row in conn.execute('SELECT evidence_ref FROM attempt_evidence')
                        if isinstance(row[0], str) and _FINAL.fullmatch(row[0])
                    )
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if {'attempt_manifests', 'attempt_manifest_files'} <= tables:
                    rows = conn.execute('''SELECT m.attempt_id, m.bundle_id, m.manifest_digest,
                        m.manifest_bytes, m.file_count, m.total_bytes,
                        f.file_id, f.byte_length, f.sha256
                        FROM attempt_manifests m JOIN attempt_manifest_files f ON f.attempt_id = m.attempt_id''')
                    for row in rows:
                        bundle_files[row[6]] = row
        final, temporary = {}, []
        for name in os.listdir(fd):
            is_final = bool(_FINAL.fullmatch(name))
            if not is_final and not _TEMP.fullmatch(name):
                continue
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid():
                continue
            item = {'name': name, 'size': entry.st_size, 'inode': entry.st_ino,
                    'device': entry.st_dev, 'modified_ns': entry.st_mtime_ns,
                    'links': entry.st_nlink}
            if is_final:
                final[name] = item
            else:
                temporary.append(item)

        missing_evidence = []
        corrupt_evidence = []
        if include_evidence:
            for ref in sorted(evidence_refs):
                binding = bundle_files.get(ref)
                if binding:
                    attempt_id, bundle_id, digest, size, count, total, _, length, sha = binding
                    try:
                        with BundleReader(root, bundle_id, max_bytes=max_evidence_bytes or 2**63 - 1) as reader:
                            manifest = reader.manifest
                            if (manifest.attempt_id != attempt_id or manifest.digest != digest
                                    or len(manifest.to_bytes()) != size or len(manifest.files) != count
                                    or sum(item.byte_length for item in manifest.files) != total):
                                raise PublicationError('committed manifest mismatch')
                            data = reader.read(ref, byte_length=length, sha256=sha)
                            state = 'ok' if not check_ppm or verify_ppm_bytes(data) else 'corrupt'
                    except (OSError, ValueError, PublicationError) as exc:
                        state = 'missing' if isinstance(exc.__cause__, FileNotFoundError) else 'corrupt'
                else:
                    state = _check_evidence_file(fd, ref, max_bytes=max_evidence_bytes, check_ppm=check_ppm)
                if state == 'missing':
                    missing_evidence.append(ref)
                elif state == 'corrupt':
                    corrupt_evidence.append(ref)

        return final, temporary, upload_refs, evidence_refs, missing_evidence, corrupt_evidence
    finally:
        os.close(fd)


def inventory(root, database):
    """Return candidate upload artifacts and missing report references, read-only.

    Entries are candidates, not proof of abandonment. A scan and a database
    snapshot cannot be made atomic with the existing upload implementation.
    """
    final, temporary, refs, _, _, _ = _scan_storage(root, database, include_evidence=False)
    return {
        'unreferenced_final': [final[name] for name in sorted(final.keys() - refs)],
        'temporary': sorted(temporary, key=lambda item: item['name']),
        'missing_references': sorted(refs - final.keys()),
        'warning': 'Candidates may be in-flight uploads; inventory is not an atomic snapshot.',
        'recovery_guidance': (
            'Stop all upload writers, take a fresh inventory, and independently verify '
            'database records and file identity before any operator-directed recovery. '
            'Preserve candidates and backups; do not attach a file to a report without '
            'independent proof of its metadata and consent.'
        ),
    }


def combined_inventory(root, database, *, max_evidence_bytes=None, check_ppm=True):
    """Return read-only inventory and integrity check across uploads and evidence."""
    final, temporary, upload_refs, evidence_refs, missing_evidence, corrupt_evidence = _scan_storage(
        root, database, include_evidence=True,
        max_evidence_bytes=max_evidence_bytes, check_ppm=check_ppm,
    )
    known_refs = upload_refs | evidence_refs
    return {
        'unreferenced_final': [final[name] for name in sorted(final.keys() - known_refs)],
        'temporary': sorted(temporary, key=lambda item: item['name']),
        'missing_upload_references': sorted(upload_refs - final.keys()),
        'missing_evidence_references': missing_evidence,
        'corrupt_evidence_references': corrupt_evidence,
        'warning': 'Candidates may be in-flight uploads or evidence writes; inventory is not an atomic snapshot.',
        'recovery_guidance': (
            'Stop all web and worker writers, take a fresh inventory, and independently verify '
            'database records before any operator-confirmed action. Never auto-delete videos or evidence.'
        ),
    }
