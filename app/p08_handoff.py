"""Build a validation-only, portable, hash-bound P08 handoff."""
import json
import math
import re
import shutil
from pathlib import Path

from app.p08_verify import digest, safe, verify


def load_records(root, records):
    from PIL import Image
    root = Path(root).resolve(strict=True)
    if not isinstance(records, list) or not records:
        raise ValueError('nonempty validation records required')
    seen = set()
    for record in records:
        if record.get('split') != 'valid':
            raise ValueError('only validation split is permitted')
        for kind in ('image', 'label'):
            name = record[kind]
            if not name.startswith('valid/' + ('images/' if kind == 'image' else 'labels/')) or name in seen:
                raise ValueError('invalid or duplicate data path')
            seen.add(name)
            path = safe(root, name)
            expected = record.get(kind + '_sha256')
            if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected) or digest(path) != expected:
                raise ValueError('input hash mismatch: ' + name)
        with Image.open(safe(root, record['image'])) as image:
            image.verify()
        for line in safe(root, record['label']).read_text().splitlines():
            parts = line.split()
            if len(parts) != 5 or parts[0] != '0':
                raise ValueError('invalid class or YOLO label')
            try:
                x, y, w, h = map(float, parts[1:])
            except ValueError:
                raise ValueError('invalid YOLO coordinates') from None
            if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0 or x-w/2 < 0 or y-h/2 < 0 or x+w/2 > 1 or y+h/2 > 1:
                raise ValueError('invalid YOLO box')
    return records


def build(data_root, model, destination, manifest_sha256, model_sha256, revision):
    data_root = Path(data_root).resolve(strict=True)
    model = Path(model).resolve(strict=True)
    destination = Path(destination).absolute()
    manifest = safe(data_root, 'manifest.json')
    if digest(manifest) != manifest_sha256 or digest(model) != model_sha256 or not revision:
        raise ValueError('manifest/model hash or revision invalid')
    raw = json.loads(manifest.read_text())
    records = [{k: item[k] for k in ('id', 'split', 'dataset', 'image', 'label', 'image_sha256', 'label_sha256')} for item in raw['items'] if item.get('split') == 'valid']
    load_records(data_root, records)
    destination.mkdir(parents=True, exist_ok=False)
    files = {}
    def put(source, name):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[name] = {'size': target.stat().st_size, 'sha256': digest(target)}
    for record in records:
        for kind in ('image', 'label'):
            put(safe(data_root, record[kind]), 'data/' + record[kind])
    (destination / 'data/records.json').write_text(json.dumps(records, indent=2) + '\n')
    records_path = destination / 'data/records.json'
    files['data/records.json'] = {'size': records_path.stat().st_size, 'sha256': digest(records_path)}
    put(model, 'model/model.onnx')
    source = Path(__file__).resolve().parent
    for name in ('p08_evaluate.py', 'p08_verify.py', 'pilot_onnx.py', 'pilot_metrics.py', '__init__.py'):
        put(source / name, 'app/' + name)
    put(source / 'p08_verify.py', 'verify.py')
    descriptor = {'schema':'p08-release-v1', 'split':'valid', 'class_map':{'0':'pothole'}, 'repository_revision':revision, 'dataset_manifest_sha256':manifest_sha256, 'model_sha256':model_sha256, 'provenance':'Source manifest digest binds original review provenance; original manifest may contain private paths and is not included.', 'files':files}
    (destination / 'release.json').write_text(json.dumps(descriptor, indent=2, sort_keys=True) + '\n')
    result = digest(destination / 'release.json')
    verify(destination, result)
    return result
