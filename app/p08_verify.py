"""Standalone verification; the release descriptor digest must be trusted separately."""
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            h.update(chunk)
    return h.hexdigest()


def safe(root, name):
    if not isinstance(name, str) or not name or '\\' in name:
        raise ValueError('invalid relative path')
    parts = PurePosixPath(name)
    if parts.is_absolute() or any(x in ('..', '.') for x in name.split('/')):
        raise ValueError('invalid relative path')
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('path outside root or not a file')
    return path


def verify(root, expected):
    root = Path(root).resolve(strict=True)
    if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('trusted descriptor SHA-256 required')
    descriptor = safe(root, 'release.json')
    if digest(descriptor) != expected:
        raise ValueError('release descriptor hash mismatch')
    data = json.loads(descriptor.read_text())
    if data.get('schema') != 'p08-release-v1' or data.get('split') != 'valid' or data.get('class_map') != {'0': 'pothole'}:
        raise ValueError('unsupported release schema, split or class map')
    files = data.get('files')
    if not isinstance(files, dict) or not files:
        raise ValueError('missing file inventory')
    # Python can prefer an unlisted package or bytecode over verified modules.
    # Reject every unlisted file and symlink before the release is imported.
    for path in root.rglob('*'):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError('symlink in release: ' + name)
        if path.is_file() and name != 'release.json' and name not in files:
            raise ValueError('unlisted file in release: ' + name)
    for name, entry in files.items():
        path = safe(root, name)
        if not isinstance(entry, dict) or path.stat().st_size != entry.get('size') or digest(path) != entry.get('sha256'):
            raise ValueError('size or hash mismatch: ' + name)
    for required in ('data/records.json', 'model/model.onnx', 'verify.py', 'app/p08_evaluate.py', 'app/pilot_onnx.py', 'app/pilot_metrics.py', 'app/p08_verify.py', 'app/__init__.py'):
        if required not in files:
            raise ValueError('missing required file: ' + required)
    return data


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('usage: verify.py RELEASE TRUSTED_RELEASE_SHA256')
    print(json.dumps(verify(sys.argv[1], sys.argv[2]), indent=2))
