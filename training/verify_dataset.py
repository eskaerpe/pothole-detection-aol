"""Verifikasi hasil ekstrak dataset v10 di data/dataset-final/ terhadap dataset-manifest.json.

Cek: jumlah per split (1775/357/251), setiap gambar dan label ada di split yang benar,
SHA-256 gambar dan label sama dengan manifest, tidak ada file tambahan.
Pemakaian: python training\\verify_dataset.py [--quick]   (--quick: tanpa hash)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MANIFEST = HERE / 'dataset-manifest.json'
EXPECTED = {'train': 1775, 'valid': 357, 'test': 251}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', type=Path, default=REPO / 'data' / 'dataset-final')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    m = json.loads(MANIFEST.read_text())
    errs = []
    want = {(r['split'], r['id']): r for r in m['records']}
    for split, n in EXPECTED.items():
        imgs = {p.stem: p for p in (a.data / split / 'images').glob('*')}
        lbls = {p.stem: p for p in (a.data / split / 'labels').glob('*.txt')}
        ids = {i for (s, i) in want if s == split}
        print(f'{split:<6}: {len(imgs)} gambar, {len(lbls)} label (harap {n})')
        if len(imgs) != n or len(lbls) != n or set(imgs) != ids or set(lbls) != ids:
            errs.append(f'{split}: isi folder tidak sama dengan manifest')
        if not a.quick:
            for i in ids & set(imgs) & set(lbls):
                r = want[(split, i)]
                if sha(imgs[i]) != r['image_sha256']:
                    errs.append(f'hash gambar beda: {split}/{i}')
                if sha(lbls[i]) != r['label_sha256']:
                    errs.append(f'hash label beda: {split}/{i}')
    print('hash        :', 'dilewati (--quick)' if a.quick else 'dicek semua')
    for e in errs[:20]:
        print('  GAGAL', e)
    print('HASIL:', 'PASS' if not errs else f'GAGAL ({len(errs)} masalah)')
    return 0 if not errs else 1


if __name__ == '__main__':
    sys.exit(main())
