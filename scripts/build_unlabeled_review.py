#!/usr/bin/env python3
"""Build a non-destructive visual index for the unannotated export."""
import csv
import json
import math
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / 'data'
OUT = ROOT / 'datasets/curation-v3-unlabeled'


def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite: {OUT}')
    paths = sorted(p for p in (ROOT / 'dataset_3/train/images').iterdir() if p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'))
    OUT.mkdir(parents=True)
    (OUT / 'sheets').mkdir()
    rows, failures = [], []
    batch = 48
    for start in range(0, len(paths), batch):
        subset = paths[start:start + batch]
        sheet = Image.new('RGB', (960, math.ceil(len(subset) / 6) * 120), 'white')
        draw = ImageDraw.Draw(sheet)
        for i, path in enumerate(subset):
            index = start + i + 1
            x, y = (i % 6) * 160, (i // 6) * 120
            try:
                with Image.open(path) as im:
                    im = im.convert('RGB')
                    im.thumbnail((156, 96))
                    sheet.paste(im, (x, y))
                draw.text((x + 2, y + 98), f'{index:04d}', fill='black')
                rows.append({'id': f'{index:04d}', 'image': path.relative_to(ROOT).as_posix(),
                             'source_hint': path.name.rsplit('.rf.', 1)[0],
                             'annotation_status': 'missing', 'review_decision': '', 'notes': ''})
            except (OSError, ValueError) as e:
                failures.append({'image': str(path), 'error': str(e)})
        sheet.save(OUT / 'sheets' / f'{start // batch + 1:03d}.jpg', quality=85)
    with (OUT / 'review.csv').open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['id', 'image', 'source_hint', 'annotation_status', 'review_decision', 'notes'])
        writer.writeheader()
        writer.writerows(rows)
    summary = {'images': len(paths), 'indexed': len(rows), 'sheets': math.ceil(len(paths) / batch),
               'failures': failures, 'status': 'unannotated; not negative; source hints are not verified video groups'}
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
