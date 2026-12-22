#!/usr/bin/env python3
"""Prepare conservative local review candidates without modifying source data."""
import csv
import hashlib
import json
import math
import shutil
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1] / 'data'
OUT = ROOT / 'datasets' / 'curation-v2'


def digest(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def parse_yolo(p):
    boxes = []
    for line in p.read_text(encoding='utf-8').splitlines():
        fields = line.split()
        if len(fields) != 5 or fields[0] != '0':
            raise ValueError('invalid YOLO fields/class')
        x, y, w, h = map(float, fields[1:])
        if not all(map(math.isfinite, (x, y, w, h))) or w <= 0 or h <= 0 or x-w/2 < -1e-6 or y-h/2 < -1e-6 or x+w/2 > 1+1e-6 or y+h/2 > 1+1e-6:
            raise ValueError('invalid YOLO bounds')
        boxes.append((x-w/2, y-h/2, x+w/2, y+h/2))
    if not boxes:
        raise ValueError('empty annotation requires review')
    return boxes


def parse_xml(p, width, height):
    root = ET.parse(p).getroot()
    if (int(root.findtext('size/width')), int(root.findtext('size/height'))) != (width, height):
        raise ValueError('XML image size mismatch')
    boxes = []
    for obj in root.findall('object'):
        if obj.findtext('name') != 'pothole':
            raise ValueError('unknown XML class')
        b = obj.find('bndbox')
        x1, y1, x2, y2 = [float(b.findtext(k)) for k in ('xmin', 'ymin', 'xmax', 'ymax')]
        if not all(map(math.isfinite, (x1,y1,x2,y2))) or not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise ValueError('invalid XML bounds')
        boxes.append((x1/width,y1/height,x2/width,y2/height))
    return boxes


def agree(a, b, tolerance=0.002):
    # Bipartite matching permits reordered objects and avoids greedy false mismatches.
    if len(a) != len(b):
        return False
    matches = {}
    def visit(i, seen):
        for j, other in enumerate(b):
            if j not in seen and max(abs(x-y) for x,y in zip(a[i],other)) <= tolerance:
                seen.add(j)
                if j not in matches or visit(matches[j], seen):
                    matches[j] = i
                    return True
        return False
    return all(visit(i, set()) for i in range(len(a)))


def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite existing output: {OUT}')
    images = sorted((ROOT/'dataset_2'/'IMG').glob('*.jpg'))
    if not images:
        raise SystemExit('No images found')
    groups = defaultdict(list)
    for image in images:
        groups[digest(image)].append(image)
    rows = []
    for sha, group in sorted(groups.items()):
        for image in group:
            txt = ROOT/'dataset_2'/'TXT'/f'{image.stem}.txt'
            xml = ROOT/'dataset_2'/'XML'/f'{image.stem}.xml'
            reasons = []
            if len(group) > 1:
                reasons.append('duplicate_group_requires_annotation_review')
            try:
                with Image.open(image) as im:
                    im.verify()
                with Image.open(image) as im:
                    width, height = im.size
                yolo = parse_yolo(txt)
                voc = parse_xml(xml, width, height)
                if not agree(yolo, voc):
                    reasons.append('yolo_xml_disagreement')
            except (OSError, ValueError, TypeError, ET.ParseError, AttributeError) as e:
                reasons.append(f'validation_error:{e}')
            rows.append({'image':image.relative_to(ROOT).as_posix(), 'yolo':txt.relative_to(ROOT).as_posix(), 'xml':xml.relative_to(ROOT).as_posix(), 'sha256':sha, 'group_size':len(group), 'status':'review' if reasons else 'candidate_unreviewed', 'reasons':';'.join(reasons)})
    OUT.mkdir(parents=True)
    (OUT/'candidate'/'images').mkdir(parents=True)
    (OUT/'candidate'/'labels').mkdir(parents=True)
    for row in rows:
        if row['status'] == 'candidate_unreviewed':
            for key, folder in [('image','images'), ('yolo','labels')]:
                src = ROOT/row[key]
                dst = OUT/'candidate'/folder/src.name
                with dst.open('xb') as out, src.open('rb') as inp:
                    shutil.copyfileobj(inp, out)
                if digest(src) != digest(dst):
                    raise RuntimeError(f'copy hash mismatch: {src}')
    with (OUT/'dataset_2_decisions.csv').open('x', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {'dataset_2_total':len(rows), 'status_counts':dict(Counter(r['status'] for r in rows)), 'notes':['Candidates have not been visually reviewed and are NOT validated ground truth.', 'Tolerance 0.002 normalized coordinates; not evidence of annotation correctness.', 'All exact duplicates held for review, not discarded.', 'No train/test split generated: source-group independence unknown.', 'Dataset 1 is indexed in curation-v1; masks not converted.', 'Dataset 3 has no annotations in current export; excluded.']}
    (OUT/'summary.json').write_text(json.dumps(summary, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
