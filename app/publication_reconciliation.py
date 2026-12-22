"""Read-only inventory of attempt publication bundles and legacy evidence.

Startup recovery must never guess. This module only *reports* what exists on
disk relative to what the database has committed; it never deletes, adopts,
moves, or repairs anything. Every entry it returns is a candidate for an
operator-directed decision, not proof of abandonment:

* a bundle under ``bundles/`` without a matching ``attempt_manifests`` row is
  an orphan from a crash between ``finalize()`` and the fenced commit;
* a directory under ``staging/`` belongs to a writer that never sealed or was
  interrupted mid-write;
* a hex-64 file directly under the storage root is legacy flat evidence from
  before bundles existed.

A scan and a database snapshot cannot be made atomic with the publication
path, so callers must treat the result as a diagnostic snapshot.
"""

import os
import re
from pathlib import Path
from typing import NamedTuple

BUNDLES_DIR = 'bundles'
STAGING_DIR = 'staging'

_HEX32 = re.compile(r'[0-9a-f]{32}')
_HEX64 = re.compile(r'[0-9a-f]{64}')


class PublicationInventory(NamedTuple):
    orphan_bundles: tuple
    staged_bundles: tuple
    legacy_files: tuple


def _entry_names(directory):
    """Names of direct entries in ``directory``; empty when it is absent."""
    try:
        entries = list(os.scandir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        raise
    names = []
    for entry in entries:
        try:
            if entry.is_symlink():
                continue
        except OSError:
            continue
        names.append(entry.name)
    return names


def _published_bundle_ids(store):
    """Bundle ids bound to a committed attempt manifest."""
    with store.connect() as conn:
        rows = conn.execute('SELECT bundle_id FROM attempt_manifests').fetchall()
    return {row[0] for row in rows if isinstance(row[0], str)}


def _upload_keys(store):
    """Storage keys owned by uploads; they share the root with legacy evidence."""
    with store.connect() as conn:
        rows = conn.execute(
            'SELECT video_storage_key FROM reports WHERE video_storage_key IS NOT NULL'
        ).fetchall()
    return {row[0] for row in rows if isinstance(row[0], str)}


def inventory_publication(storage_root, store):
    """Return the publication inventory without modifying the filesystem."""
    root = Path(storage_root)
    published = _published_bundle_ids(store)
    uploads = _upload_keys(store)

    orphan_bundles = tuple(sorted(
        name for name in _entry_names(root / BUNDLES_DIR)
        if name not in published
    ))
    staged_bundles = tuple(sorted(_entry_names(root / STAGING_DIR)))
    legacy_files = tuple(sorted(
        name for name in _entry_names(root)
        if _HEX64.fullmatch(name) and name not in uploads and (root / name).is_file()
    ))
    return PublicationInventory(
        orphan_bundles=orphan_bundles,
        staged_bundles=staged_bundles,
        legacy_files=legacy_files,
    )
