"""P08 v10 exp1: evaluasi data test satu kali saja (bersegel).

Model terpilih dari validasi: exp1, models/final/best.pt
(SHA-256 65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae).

Skrip ini hanya menjalankan `YOLO(...).val(split='test')`. Tidak ada training, tidak ada
fine-tune, tidak ada pemilihan ambang, dan bobot tidak diubah (hash dicek sebelum dan sesudah).
Pengaturan sama persis dengan evaluasi validasi di train_baseline.py / train_final.py:
imgsz 640, conf 0.001, iou NMS 0.6, batch 8 (turun 4 -> 2 hanya bila VRAM habis).

Segel:
  1. Semua cek awal (GPU, hash bobot, jumlah gambar test 251, belum pernah dijalankan) dilakukan
     SEBELUM test disentuh. Bila ada yang gagal, skrip berhenti tanpa membuat segel.
  2. Tepat sebelum evaluasi, file segel models/final/test-eval.lock dibuat
     (mode eksklusif). Mulai saat itu test dianggap SUDAH DIBUKA.
  3. Bila test-eval.lock atau test-eval.json sudah ada, skrip MENOLAK berjalan.
     Jika evaluasi gagal di tengah jalan, segel tetap ada; jangan hapus diam-diam: catat di
     EVIDENCE.md dan putuskan bersama apakah boleh diulang.

Keluaran:
  - models/final/test-eval.json  (metrik P, R, mAP50, mAP50-95, hash, jumlah gambar, waktu)
  - bagian baru ditambahkan di akhir models/final/README.md
  - keluaran mentah Ultralytics di training/runs/test-eval/exp1/
  (Ultralytics juga bisa membuat cache label data/dataset-final/test/labels.cache; itu normal.)

Pemakaian (PowerShell, dari folder repo):
  .\\.venv-train\\Scripts\\python.exe training\\evaluate_test.py --check   # cek saja, tanpa membuka test
  .\\.venv-train\\Scripts\\python.exe training\\evaluate_test.py           # evaluasi test (sekali)
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import platform
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

WEIGHTS_DIR = REPO / 'models' / 'final'
WEIGHTS = WEIGHTS_DIR / 'best.pt'
EXPECTED_SHA = '65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae'
DATASET_ZIP_SHA = '6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0'
DATA_DIR = REPO / 'data' / 'dataset-final'
EXPECTED_TEST = 251
LOCK = WEIGHTS_DIR / 'test-eval.lock'
RESULT = WEIGHTS_DIR / 'test-eval.json'
README = WEIGHTS_DIR / 'README.md'
RAW_OUT = HERE / 'runs' / 'test-eval'
VAL_REF = {'precision': 0.6765455240477597, 'recall': 0.5885947046843177,
           'map50': 0.593955768222577, 'map50_95': 0.35760680587049887}
SETTINGS = {'imgsz': 640, 'conf': 0.001, 'iou': 0.6, 'split': 'test'}


def log(msg: str) -> None:
    print(msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec='seconds')


def count_test() -> dict:
    imgs = {p.stem for p in (DATA_DIR / 'test' / 'images').glob('*')
            if p.suffix.lower() in ('.jpg', '.jpeg', '.png')}
    lbls = {p.stem for p in (DATA_DIR / 'test' / 'labels').glob('*.txt')}
    return {'images': len(imgs), 'labels': len(lbls), 'no_label': len(imgs - lbls), 'orphan_label': len(lbls - imgs)}


def prechecks() -> tuple[bool, dict]:
    ok = True
    info: dict = {}
    if LOCK.exists() or RESULT.exists():
        log(f'DITOLAK: evaluasi test sudah pernah dijalankan ({LOCK.name if LOCK.exists() else RESULT.name} ada).')
        log('Test hanya boleh dievaluasi sekali. Lihat test-eval.json / EVIDENCE.md.')
        return False, info
    if (RAW_OUT / 'exp1').exists():
        log(f'DITOLAK: folder keluaran {RAW_OUT / "exp1"} sudah ada.')
        return False, info
    try:
        import torch
        import ultralytics
    except ImportError as e:
        log(f'GAGAL: {e}. Aktifkan/pakai .venv-train.')
        return False, info
    cuda = torch.cuda.is_available()
    info['python'] = platform.python_version()
    info['torch'] = torch.__version__
    info['ultralytics'] = ultralytics.__version__
    info['gpu'] = torch.cuda.get_device_name(0) if cuda else None
    log(f'python {info["python"]}, torch {info["torch"]}, ultralytics {info["ultralytics"]}, GPU {info["gpu"]}')
    if not cuda:
        log('GAGAL: CUDA tidak terdeteksi. Pasang charger, cek nvidia-smi, lalu ulangi.')
        ok = False
    if not WEIGHTS.exists():
        log(f'GAGAL: {WEIGHTS} tidak ada.')
        return False, info
    got = sha256(WEIGHTS)
    info['weights_sha256'] = got
    log(f'bobot  : {WEIGHTS.relative_to(REPO)} SHA-256 {"OK" if got == EXPECTED_SHA else "TIDAK COCOK: " + got}')
    ok &= got == EXPECTED_SHA
    if not (DATA_DIR / 'data.yaml').exists():
        log(f'GAGAL: {DATA_DIR / "data.yaml"} tidak ada.')
        return False, info
    c = count_test()
    info['test_counts'] = c
    good = c['images'] == EXPECTED_TEST and c['no_label'] == 0 and c['orphan_label'] == 0
    log(f'test   : {c["images"]} gambar, {c["labels"]} label (harap {EXPECTED_TEST}) {"OK" if good else "TIDAK COCOK"}')
    ok &= good
    return ok, info


def write_yaml(out_dir: Path) -> Path:
    """Salinan data.yaml dengan path absolut (data.yaml asli tidak diubah)."""
    lines = [l for l in (DATA_DIR / 'data.yaml').read_text().splitlines() if not l.startswith('path:')]
    path = out_dir / 'data-test.yaml'
    path.write_text('\n'.join([f'path: {DATA_DIR.as_posix()}'] + lines) + '\n')
    return path


def run_val(yaml_path: Path, workers: int):
    from ultralytics import YOLO
    import gc
    import torch
    last = None
    for b in (8, 4, 2):
        try:
            m = YOLO(str(WEIGHTS)).val(data=str(yaml_path), split='test', imgsz=SETTINGS['imgsz'], batch=b,
                                       device='0', conf=SETTINGS['conf'], iou=SETTINGS['iou'], workers=workers,
                                       project=str(RAW_OUT), name='exp1', exist_ok=True, plots=True)
            return m, b
        except Exception as e:  # noqa: BLE001
            if 'out of memory' not in str(e).lower() and type(e).__name__ != 'OutOfMemoryError':
                raise
            last = e
            log(f'Kehabisan VRAM pada batch {b}, mencoba batch lebih kecil (bobot dan data sama).')
            gc.collect()
            torch.cuda.empty_cache()
    raise RuntimeError(f'evaluasi gagal di semua batch: {last}')


def readme_section(res: dict) -> str:
    t, v = res['test'], VAL_REF
    return f"""

## Evaluasi TEST satu kali ({res['timestamp']})

Dijalankan sekali oleh `training/evaluate_test.py` (bersegel `test-eval.lock`; detail di `test-eval.json`).
Bobot `best.pt` SHA-256 `{res['weights_sha256']}` (dicek sebelum dan sesudah). {res['test_images']} gambar test, {res['test_instances']} objek.
Pengaturan sama dengan validasi: imgsz {SETTINGS['imgsz']}, conf {SETTINGS['conf']}, iou {SETTINGS['iou']}, batch {res['batch']}.

| Split | Precision | Recall | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|
| valid (357) | {v['precision']:.3f} | {v['recall']:.3f} | {v['map50']:.3f} | {v['map50_95']:.3f} |
| **test ({res['test_images']})** | **{t['precision']:.3f}** | **{t['recall']:.3f}** | **{t['map50']:.3f}** | **{t['map50_95']:.3f}** |

Angka test ini final untuk exp1 dan tidak boleh dipakai untuk memilih model atau ambang lagi.
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check', action='store_true', help='hanya cek awal; test tidak dibuka, segel tidak dibuat')
    ap.add_argument('--workers', type=int, default=2, help='Windows: 0-2; pakai 0 bila ada error DataLoader')
    args = ap.parse_args()

    log('== Cek awal (test belum dibuka) ==')
    ok, info = prechecks()
    if not ok:
        log('Berhenti. Tidak ada segel yang dibuat, test tidak dibuka.')
        return 1
    if args.check:
        log('Cek awal OK. Jalankan tanpa --check untuk evaluasi test (hanya sekali).')
        return 0

    started = now()
    with LOCK.open('x', encoding='utf-8') as f:  # 'x' = gagal bila sudah ada
        json.dump({'status': 'test dibuka', 'started': started, 'weights_sha256': info['weights_sha256'],
                   'script': 'training/evaluate_test.py'}, f, indent=1)
    log(f'Segel dibuat: {LOCK.relative_to(REPO)} ({started}). Test sekarang dianggap sudah dibuka.')

    RAW_OUT.mkdir(parents=True, exist_ok=True)
    yaml_path = write_yaml(RAW_OUT)
    log('== Evaluasi test (tanpa training) ==')
    m, batch = run_val(yaml_path, args.workers)

    after = sha256(WEIGHTS)
    if after != EXPECTED_SHA:
        log(f'PERINGATAN: hash bobot berubah setelah evaluasi: {after}')
    try:
        instances = int(sum(m.nt_per_class))
    except Exception:  # noqa: BLE001
        instances = None
    res = {
        'model': 'p08-v10-exp1 (run 20261215-195257)',
        'weights': 'models/final/best.pt',
        'weights_sha256': info['weights_sha256'],
        'weights_sha256_after': after,
        'dataset': 'v10',
        'dataset_zip_sha256': DATASET_ZIP_SHA,
        'split': 'test',
        'test_images': info['test_counts']['images'],
        'test_instances': instances,
        'settings': {**SETTINGS, 'batch': batch, 'device': info['gpu']},
        'batch': batch,
        'test': {'precision': float(m.box.mp), 'recall': float(m.box.mr),
                 'map50': float(m.box.map50), 'map50_95': float(m.box.map)},
        'valid_reference': VAL_REF,
        'speed_ms_per_image': {k: round(float(v), 3) for k, v in getattr(m, 'speed', {}).items()},
        'timestamp': now(),
        'started': started,
        'env': {k: info[k] for k in ('python', 'torch', 'ultralytics', 'gpu')},
        'raw_output': 'training/runs/test-eval/exp1/',
        'note': 'Evaluasi test satu kali, bersegel. Tidak boleh dipakai untuk memilih model/ambang.',
    }
    with RESULT.open('x', encoding='utf-8') as f:
        json.dump(res, f, indent=1)
    with README.open('a', encoding='utf-8') as f:
        f.write(readme_section(res))
    with LOCK.open('a', encoding='utf-8') as f:
        f.write(f'\nselesai {res["timestamp"]}\n')

    t = res['test']
    log('== HASIL TEST (final, satu kali) ==')
    log(f'gambar {res["test_images"]}, objek {instances}, batch {batch}')
    log(f'P {t["precision"]:.3f}  R {t["recall"]:.3f}  mAP50 {t["map50"]:.3f}  mAP50-95 {t["map50_95"]:.3f}')
    log(f'(valid: P {VAL_REF["precision"]:.3f}  R {VAL_REF["recall"]:.3f}  mAP50 {VAL_REF["map50"]:.3f}  '
        f'mAP50-95 {VAL_REF["map50_95"]:.3f})')
    log(f'hash bobot sesudah: {"SAMA" if after == EXPECTED_SHA else "BERUBAH"}')
    log(f'Tersimpan: {RESULT.relative_to(REPO)} dan bagian baru di README.md')
    return 0


if __name__ == '__main__':  # wajib di Windows agar DataLoader workers tidak menjalankan ulang skrip
    sys.exit(main())
