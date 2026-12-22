#!/usr/bin/env python3
"""Snapshot Dataset 2 review decisions without changing annotations or decisions."""
import argparse
import hashlib
import json
import math
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from PIL import Image

XML_NOTES = {'xml benar, yolo salah', 'yolo salah, xml yang benar.'}


def classify_note(note):
    parts = [part.strip().lower() for part in note.split(';')]
    return 'xml' if parts and all(part in XML_NOTES for part in parts) else 'human'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(root, path):
    target = (root / path).resolve()
    if not target.is_relative_to((root / 'dataset_2').resolve()):
        raise ValueError('source path outside dataset_2')
    data = target.read_bytes()
    return {'path': path, 'sha256': digest(data)}, data


def xml_candidate(image_bytes, xml_bytes, image_path):
    import io
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        width, height = image.size
    root = ET.fromstring(xml_bytes)
    if root.findtext('filename') != Path(image_path).name:
        raise ValueError('XML filename does not match image')
    if int(root.findtext('size/width', '0')) != width or int(root.findtext('size/height', '0')) != height:
        raise ValueError('XML dimensions do not match image')
    objects = root.findall('object')
    if not objects:
        raise ValueError('XML contains no objects')
    lines = []
    for obj in objects:
        if obj.findtext('name') != 'pothole':
            raise ValueError('unknown XML class')
        values = [float(obj.findtext('bndbox/' + key, 'nan')) for key in ('xmin', 'ymin', 'xmax', 'ymax')]
        x1, y1, x2, y2 = values
        if not all(math.isfinite(v) for v in values) or not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise ValueError('invalid XML box bounds')
        normalized = ((x1+x2)/(2*width), (y1+y2)/(2*height), (x2-x1)/width, (y2-y1)/height)
        lines.append('0 ' + ' '.join(format(v, '.12g') for v in normalized))
    return lines


def build_manifest(root, rows, store, store_hash, records_hash):
    reviews = store['reviews']
    items, ids = [], set()
    for row in rows:
        item_id = 'd2:' + Path(row['image']).stem
        if item_id in ids:
            raise ValueError('duplicate review id: ' + item_id)
        ids.add(item_id)
        review = reviews.get(item_id, {})
        decision = review.get('decision')
        category = {'approve': 'accepted', 'reject': 'excluded', 'uncertain': 'uncertain'}.get(decision, 'needs_human')
        reason = {'approve': 'human approved; source label not independently validated', 'reject': 'human rejected', 'uncertain': 'human marked uncertain'}.get(decision, 'pending or revision requires human judgment')
        sources, data = {}, {}
        failures = []
        for name, key in [('image', 'image'), ('yolo', 'yolo'), ('xml', 'xml')]:
            try:
                sources[name], data[name] = source(root, row[key])
            except (OSError, ValueError, KeyError) as exc:
                sources[name] = {'path': row.get(key), 'sha256': None}
                failures.append(f'{name}: {exc}')
        candidate = None
        if decision == 'revise' and classify_note(review.get('notes', '')) == 'xml' and not failures:
            try:
                candidate = xml_candidate(data['image'], data['xml'], row['image'])
                category, reason = 'corrected_candidate', 'review explicitly selects XML; structural validation passed'
            except (ValueError, TypeError, ET.ParseError, OSError) as exc:
                reason = f'XML validation failed: {exc}'
        elif failures:
            reason += '; source unavailable: ' + '; '.join(failures)
            if category == 'accepted':
                category = 'needs_human'
        item = {'id': item_id, 'category': category, 'reason': reason, 'review': review, 'sources': sources}
        if candidate is not None:
            item['candidate_yolo'] = candidate
        items.append(item)
    return {'schema_version': 1, 'scope': 'dry run only; not a training dataset', 'input_sha256': {'reviews': store_hash, 'records': records_hash}, 'counts': dict(sorted(Counter(x['category'] for x in items).items())), 'orphan_review_ids': sorted(k for k in reviews if k.startswith('d2:') and k not in ids), 'items': items}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1] / 'data')
    parser.add_argument('--output', type=Path, required=True, help='new JSON file outside the source dataset and active review store')
    args = parser.parse_args()
    root = args.root.resolve()
    review_path = Path(__file__).with_name('approval_review.json')
    records_path = root / 'datasets/curation-v7-dataset2-human-review/records.json'
    output = args.output.resolve()
    if output.is_relative_to(root / 'dataset_2') or output in {review_path, records_path}:
        parser.error('output must not overwrite inputs or be inside dataset_2')
    review_bytes, records_bytes = review_path.read_bytes(), records_path.read_bytes()
    manifest = build_manifest(root, json.loads(records_bytes), json.loads(review_bytes), digest(review_bytes), digest(records_bytes))
    if review_path.read_bytes() != review_bytes or records_path.read_bytes() != records_bytes:
        raise RuntimeError('review or records changed during snapshot; rerun')
    with output.open('x', encoding='utf-8') as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    print(json.dumps({'output': str(output), 'counts': manifest['counts'], 'orphan_review_ids': manifest['orphan_review_ids']}))


if __name__ == '__main__':
    main()
