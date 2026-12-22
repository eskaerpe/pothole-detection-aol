#!/usr/bin/env python3
"""Index image hashes across dataset 2 and dataset 3 without modifying sources."""
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'data'
OUT = ROOT / 'datasets/curation-v3-image-index-v2'


def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite: {OUT}')
    paths = []
    for name, root in [('dataset_2', ROOT / 'dataset_2/IMG'), ('dataset_3', ROOT / 'dataset_3')]:
        paths.extend((name, p) for p in root.rglob('*') if p.is_file() and p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'))
    rows, groups = [], defaultdict(list)
    for name, path in sorted(paths):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        row = {'dataset': name, 'path': path.relative_to(ROOT).as_posix(), 'sha256': digest}
        rows.append(row)
        groups[digest].append(row)
    OUT.mkdir(parents=True)
    with (OUT / 'images.csv').open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['dataset', 'path', 'sha256'])
        writer.writeheader()
        writer.writerows(rows)
    duplicates = [g for g in groups.values() if len(g) > 1]
    cross = [g for g in duplicates if len({r['dataset'] for r in g}) > 1]
    summary = {'counts': dict(Counter(r['dataset'] for r in rows)), 'unique_sha256': len(groups),
               'duplicate_groups': len(duplicates), 'cross_dataset_groups': len(cross),
               'scope': 'dataset_2 and dataset_3 image files only; no video frame comparisons; exact bytes only'}
    (OUT / 'duplicate_groups.json').write_text(json.dumps(duplicates, indent=2) + '\n')
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
