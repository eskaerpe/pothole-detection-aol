#!/usr/bin/env python3
"""Generate dataset 2 overlay images for manual annotation review."""
import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / 'data'
OUT = ROOT / 'datasets' / 'curation-v3-review'


def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite: {OUT}')
    with (ROOT / 'datasets/curation-v2/dataset_2_decisions.csv').open(newline='', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    OUT.mkdir(parents=True)
    (OUT / 'overlays').mkdir()
    failures = []
    for row in rows:
        try:
            with Image.open(ROOT / row['image']) as im:
                im = im.convert('RGB')
                width, height = im.size
                d = ImageDraw.Draw(im)
                for line in (ROOT / row['yolo']).read_text().splitlines():
                    fields = line.split()
                    if len(fields) != 5:
                        continue
                    _, x, y, w, h = fields
                    x, y, w, h = map(float, (x, y, w, h))
                    coords = ((x-w/2)*width, (y-h/2)*height, (x+w/2)*width, (y+h/2)*height)
                    if coords[0] < coords[2] and coords[1] < coords[3]:
                        d.rectangle(coords, outline='red', width=3)
                root = ET.parse(ROOT / row['xml']).getroot()
                for obj in root.findall('object'):
                    b = obj.find('bndbox')
                    coords = tuple(float(b.findtext(k)) for k in ('xmin', 'ymin', 'xmax', 'ymax'))
                    if coords[0] < coords[2] and coords[1] < coords[3]:
                        d.rectangle(coords, outline='cyan', width=2)
                im.thumbnail((1280, 1280))
                im.save(OUT / 'overlays' / (Path(row['image']).stem + '.jpg'), quality=88)
        except (OSError, ValueError, TypeError, AttributeError, ET.ParseError) as e:
            failures.append({'image': row['image'], 'error': str(e)})
    with (OUT / 'review.csv').open('x', newline='', encoding='utf-8') as f:
        fields = list(rows[0]) + ['decision', 'reviewer', 'notes']
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    summary = {'inputs': len(rows), 'overlays': len(rows)-len(failures), 'failures': failures,
               'legend': 'red=YOLO, cyan=XML; overlays are review aids, not validated labels',
               'status': 'all images require visual review; no labels corrected'}
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
