"""Limited local byte and split checks for protocol-shaped pilot records.

This is not a dataset, annotation, permission, or evaluation validator.
"""
import hashlib
import re
from pathlib import Path

from app.pilot_split_audit import audit_split_leakage


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError('IDs must be nonempty strings without surrounding whitespace')
    return value


def _check_file(root, name, expected):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError('local file path must be a nonempty relative path')
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('sha256 must be 64 lowercase hexadecimal characters')
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('file must be inside the data root')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f'hash mismatch: {name}')


def audit_protocol_files(data_root, videos, frames):
    """Check local source/frame hashes, IDs and declared cross-split leakage only.

    source_uri_or_private_reference must be a local path relative to data_root
    for this helper; private references/URIs need a separately reviewed resolver.
    """
    root = Path(data_root).resolve(strict=True)
    if not root.is_dir() or not isinstance(videos, list) or not videos or not isinstance(frames, list) or not frames:
        raise ValueError('a directory and nonempty video and frame lists are required')
    sources = {}
    video_audit = []
    frame_audit = []
    ids = set()
    for video in videos:
        source = _identifier(video['source_id'])
        if source in sources:
            raise ValueError('duplicate source_id')
        if video['split'] not in ('calibration', 'held-out'):
            raise ValueError('split must be calibration or held-out')
        sources[source] = video
        video_audit.append({'split': video['split'], 'group': video['capture_group'], 'sha256': video['sha256']})
        _check_file(root, video['source_uri_or_private_reference'], video['sha256'])
    for frame in frames:
        frame_id = _identifier(frame['frame_id'])
        if frame_id in ids:
            raise ValueError('duplicate frame_id')
        ids.add(frame_id)
        source_id = _identifier(frame['source_id'])
        if source_id not in sources:
            raise ValueError('unknown source_id')
        source = sources[source_id]
        frame_audit.append({'split': source['split'], 'group': source['capture_group'], 'sha256': frame['image_sha256']})
        _check_file(root, frame['image_path'], frame['image_sha256'])
    for records in (video_audit, frame_audit):
        leaks = audit_split_leakage(records)
        if leaks['group_leaks'] or leaks['content_leaks']:
            raise ValueError(f'split leakage: {leaks}')
    return {'videos': len(videos), 'frames': len(frames)}
