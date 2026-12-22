"""Check supplied pilot manifest metadata for cross-split leakage."""

import re


def audit_split_leakage(records):
    if not isinstance(records, (list, tuple)) or not records:
        raise ValueError('a nonempty list of records is required')
    groups = {}
    hashes = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('each record must be a mapping')
        split, group, digest = (record.get(key) for key in ('split', 'group', 'sha256'))
        if any(not isinstance(value, str) or not value.strip() or value != value.strip()
               for value in (split, group)):
            raise ValueError('split and source group must be nonempty strings without surrounding whitespace')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('sha256 must be 64 lowercase hexadecimal characters')
        groups.setdefault(group, set()).add(split)
        hashes.setdefault(digest, set()).add(split)
    return {
        'group_leaks': {key: tuple(sorted(value)) for key, value in sorted(groups.items()) if len(value) > 1},
        'content_leaks': {key: tuple(sorted(value)) for key, value in sorted(hashes.items()) if len(value) > 1},
    }
