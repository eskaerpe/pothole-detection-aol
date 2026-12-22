#!/usr/bin/env python3
"""Create filename-based source candidates, not verified independent sources."""
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'data'
IMAGES = ROOT / 'dataset_3/train/images'
OUT = ROOT / 'datasets/curation-v4-dataset3-groups'
VIDEO = re.compile(r'^(.*?)_mp4-(\d+)_jpg$', re.IGNORECASE)
CAMERA = re.compile(r'^(AM_sunny_CI04_\d{8}_\d{6})_(\d+)_(\d+)_jpg$', re.IGNORECASE)
VARIANTS = {
    'DASH CAM 2016 01 29 (42 Miles of Potholes)',
    'DASH_CAM_2016_01_29_-42_Miles_of_Potholes-',
}


def classify(name):
    original = name.rsplit('.rf.', 1)[0]
    match = VIDEO.fullmatch(original)
    if match:
        stem, frame = match.groups()
        relation = 'possible_dash_cam_2016_01_29_variant' if stem in VARIANTS else ''
        return 'video:' + stem, 'video_stem', stem, frame, relation, 'Review source and frame overlap; filename is not provenance.'
    match = CAMERA.fullmatch(original)
    if match:
        stem, frame, variant = match.groups()
        return 'camera_prefix:' + stem, 'camera_prefix_uncertain', stem, frame, '', 'Timestamp-like prefix is a candidate only; suffix meaning and source require review.'
    return 'unresolved', 'unresolved_bucket', '', '', '', 'Unresolved bucket is NOT a shared source; inspect each image and metadata.'


def main():
    if OUT.exists():
        raise SystemExit(f'Refusing to overwrite: {OUT}')
    paths = sorted(p for p in IMAGES.iterdir() if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'})
    if not paths:
        raise SystemExit(f'No images found in {IMAGES}')
    rows = []
    grouped = defaultdict(list)
    for path in paths:
        group, kind, stem, frame, relation, note = classify(path.name)
        row = {'image': path.relative_to(ROOT).as_posix(), 'original_filename_hint': path.name.rsplit('.rf.', 1)[0],
               'candidate_group': group, 'group_kind': kind, 'source_stem_hint': stem,
               'frame_hint': frame, 'possible_variant_relation': relation,
               'manual_review_required': 'yes', 'review_note': note}
        rows.append(row)
        grouped[group].append(row)
    summary_rows = []
    for group, members in sorted(grouped.items()):
        first = members[0]
        summary_rows.append({'candidate_group': group, 'group_kind': first['group_kind'], 'image_count': len(members),
                             'possible_variant_relation': first['possible_variant_relation'],
                             'manual_review_required': 'yes', 'review_note': first['review_note']})
    assert sum(row['image_count'] for row in summary_rows) == len(paths)
    OUT.mkdir(parents=True)
    for filename, data in [('manifest.csv', rows), ('groups.csv', summary_rows)]:
        with (OUT / filename).open('x', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    summary = {'image_count': len(paths), 'group_row_count': len(summary_rows),
               'images_by_group_kind': dict(sorted(Counter(row['group_kind'] for row in rows).items())),
               'group_rows_by_kind': dict(sorted(Counter(row['group_kind'] for row in summary_rows).items())),
               'interpretation': 'Filename candidates only; all require manual review. Unresolved is a bucket, not a source. No independence is established. Variant relation is a suggestion, not a merge.'}
    with (OUT / 'summary.json').open('x', encoding='utf-8') as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
