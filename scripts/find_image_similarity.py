#!/usr/bin/env python3
"""Index cross-dataset perceptual similarity candidates, not duplicate verdicts."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

ROOT = Path(__file__).resolve().parents[1] / 'data'
INDEX = ROOT / 'datasets/curation-v3-image-index-v2/images.csv'
OUTPUT = ROOT / 'datasets/curation-v3-image-similarity-v1'
D_LIMIT = 8
P_LIMIT = 10


def fingerprints(image):
    image = ImageOps.exif_transpose(image).convert('L')
    small = np.asarray(image.resize ( (9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    dhash = sum(int(bit) << i for i, bit in enumerate((small[:, 1:] > small[:, :-1]).flat))
    pixels = np.asarray(image.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    x = np.arange(32)
    k = np.arange(8)[:, None]
    cosines = np.cos(np.pi * (2 * x + 1) * k / 64)
    coeff = (cosines @ pixels @ cosines.T).flatten()[1:]
    phash = sum(int(bit) << i for i, bit in enumerate(coeff > np.median(coeff)))
    return dhash, phash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT, help='New output directory; must not exist')
    args = parser.parse_args()
    rows = {'dataset_2': [], 'dataset_3': []}
    failures = []
    indexed = Counter()
    with INDEX.open(newline='', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            dataset = row['dataset']
            if dataset not in rows:
                continue
            indexed[dataset] += 1
            try:
                with Image.open(ROOT / row['path']) as image:
                    d, p = fingerprints(image)
                rows[dataset].append((row['path'], row['sha256'], d, p))
            except (OSError, ValueError, UnidentifiedImageError) as exc:
                failures.append({'dataset': dataset, 'path': row['path'], 'error': str(exc)})
    args.output.mkdir(parents=True, exist_ok=False)
    count = exact = d_hits = p_hits = 0
    with (args.output / 'candidate_pairs.csv').open('x', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['dataset_2_path', 'dataset_3_path', 'dhash_distance', 'phash_distance', 'indexed_sha256_equal'])
        for path2, sha2, d2, p2 in rows['dataset_2']:
            for path3, sha3, d3, p3 in rows['dataset_3']:
                dd, pd = (d2 ^ d3).bit_count(), (p2 ^ p3).bit_count()
                if dd <= D_LIMIT or pd <= P_LIMIT:
                    equal = bool(sha2 and sha3 and sha2 == sha3)
                    writer.writerow([path2, path3, dd, pd, str(equal).lower()])
                    count += 1
                    exact += equal
                    d_hits += dd <= D_LIMIT
                    p_hits += pd <= P_LIMIT
    with (args.output / 'failures.csv').open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['dataset', 'path', 'error'])
        writer.writeheader()
        writer.writerows(failures)
    summary = {
        'input_index': str(INDEX.relative_to(ROOT)),
        'method': 'EXIF transpose, grayscale, Lanczos resize; 64-bit horizontal difference hash (9x8) and 63-bit low-frequency DCT median hash (32x32, DC excluded); exhaustive cross-dataset comparisons; candidate if either distance passes',
        'thresholds': {'dhash_hamming_at_most': D_LIMIT, 'phash_hamming_at_most': P_LIMIT},
        'indexed_images': dict(indexed),
        'decoded_images': {k: len(v) for k, v in rows.items()},
        'failed_images': len(failures),
        'cross_dataset_pairs_compared': len(rows['dataset_2']) * len(rows['dataset_3']),
        'candidate_pairs': count, 'dhash_threshold_pairs': d_hits, 'phash_threshold_pairs': p_hits,
        'candidate_pairs_with_equal_indexed_sha256': exact,
        'limitations': 'Candidates require human review, not duplicate verdicts. Thresholds are heuristic, not calibrated; crops, rotations, viewpoint changes and overlays may be missed, and similar textures may collide. SHA256 values are taken from the input index and not recomputed. Decode failures are excluded.'
    }
    with (args.output / 'summary.json').open('x', encoding='utf-8') as f:
        json.dump(summary, f, indent=2)
        f.write('\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
