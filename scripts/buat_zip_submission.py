"""Membuat zip pengumpulan tugas dari folder project ini.

Yang dimasukkan: README.md, requirements.txt, pytest.ini, app/, scripts/, tests/, notebooks/, docs/,
skrip training (training/*.py, training/README.md, training/dataset-manifest.json),
models/pothole-baseline.json, dan models/final/ (best.onnx, best.pt, metrik, grafik).

Yang tidak dimasukkan: .venv/, .venv-train/, .git/, cache (__pycache__, .pytest_cache), .claude/,
_arsip/, data/ (dataset ratusan MB), models/pretrained/, training/runs/, dan paket
models/final/hasil-*.zip (isinya sudah ada sebagai berkas terpisah di models/final/).

Pemakaian (dari folder project; Windows atau WSL):
  python scripts/buat_zip_submission.py               # -> submission-pothole-detection.zip
  python scripts/buat_zip_submission.py --tanpa-pt    # tanpa models/final/best.pt (zip lebih kecil)
  python scripts/buat_zip_submission.py --dengan-video  # ikut sertakan data/real_video/ (video contoh demo)
  python scripts/buat_zip_submission.py --daftar      # hanya tampilkan daftar berkas, tidak membuat zip
Skrip tidak pernah menimpa zip yang sudah ada; pakai --keluaran untuk nama lain.
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ['app', 'scripts', 'tests', 'notebooks', 'docs', 'models/final']
FILES = ['README.md', 'requirements.txt', 'pytest.ini', 'models/pothole-baseline.json',
         'training/README.md', 'training/dataset-manifest.json']
SKIP_DIRS = {'__pycache__', '.pytest_cache', '.ipynb_checkpoints'}
SKIP_SUFFIX = {'.pyc', '.pyo'}


def collect(no_pt: bool, video: bool) -> list[Path]:
    out = [ROOT / f for f in FILES]
    out += sorted((ROOT / 'training').glob('*.py'))
    folders = FOLDERS + (['data/real_video'] if video else [])
    for folder in folders:
        for p in sorted((ROOT / folder).rglob('*')):
            if not p.is_file() or SKIP_DIRS & set(p.relative_to(ROOT).parts) or p.suffix in SKIP_SUFFIX:
                continue
            rel = p.relative_to(ROOT).as_posix()
            if rel.startswith('models/final/hasil-') and rel.endswith('.zip'):
                continue
            if no_pt and rel == 'models/final/best.pt':
                continue
            out.append(p)
    missing = [p for p in out if not p.is_file()]
    if missing:
        sys.exit('Berkas wajib tidak ditemukan: ' + ', '.join(str(p.relative_to(ROOT)) for p in missing))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--keluaran', type=Path, default=ROOT / 'submission-pothole-detection.zip')
    ap.add_argument('--tanpa-pt', action='store_true')
    ap.add_argument('--dengan-video', action='store_true')
    ap.add_argument('--daftar', action='store_true')
    a = ap.parse_args()
    files = collect(a.tanpa_pt, a.dengan_video)
    total = sum(p.stat().st_size for p in files)
    if a.daftar:
        for p in files:
            print(p.relative_to(ROOT).as_posix())
        print(f'{len(files)} berkas, {total / 1e6:.1f} MB sebelum dikompres')
        return 0
    if a.keluaran.exists():
        sys.exit(f'{a.keluaran} sudah ada; hapus sendiri atau pakai --keluaran <nama lain>.')
    with zipfile.ZipFile(a.keluaran, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in files:
            z.write(p, 'pothole-detection-aol/' + p.relative_to(ROOT).as_posix())
    print(f'Selesai: {a.keluaran} ({len(files)} berkas, {a.keluaran.stat().st_size / 1e6:.1f} MB)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
