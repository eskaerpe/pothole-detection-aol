"""P08 v10: fine-tune YOLOv8 satu kelas `pothole` di GPU laptop (Windows), dataset v10.

Salinan dari _arsip/work/p08-v9-local/train_local.py (v9 tidak diubah). Bedanya hanya:
  - data default data/dataset-final (ekstrak data/dataset-final.zip, split berbasis rekaman),
  - hasil ke training/runs/baseline/<RUN_ID>/, paket hasil-v10-<RUN_ID>.zip,
  - di akhir, artefak final otomatis DISALIN ke models/hasil-training/p08-v10-local-<TANGGAL>/ (+ SHA256SUMS.txt, README.md),
  - summary.json mencatat hash bobot awal dan hash best.pt hasil secara terpisah.
Bobot awal sama dengan v9 (PeterHdd, models/pretrained/best.pt) agar v9 dan v10 bisa dibandingkan.

Alur: 1. cek GPU, 2. verifikasi hash bobot + jumlah data, 3. baseline PeterHdd pada validasi,
  4. fine-tune, 5. evaluasi tuned pada validasi, 6. buat zip hasil, 7. salin ke models/hasil-training/.
  8. Evaluasi test TERKUNCI (LOCK_TEST_DECISION = False). Jangan diubah sebelum
     model dan ambang dipilih dari validasi.

Pemakaian (PowerShell, dari folder repo, venv .venv-train aktif):
  python training\\train_baseline.py --smoke     # cek saja, tanpa training
  python training\\train_baseline.py             # training penuh
  python training\\train_baseline.py --resume training\\runs\\baseline\\<RUN_ID>
  python training\\train_baseline.py --export-only training\\runs\\baseline\\<RUN_ID>   # salin ulang ke models/hasil-training/

Hasil kerja masuk ke training\\runs\\baseline\\<RUN_ID>\\; artefak final ke models\\hasil-training\\p08-v10-local-<TANGGAL>\\.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
import zipfile
import hashlib
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

EXPECTED_WEIGHTS_SHA = 'af2ac6ce7bfec72e71643659ac946caf80ced84869e526a60135c457abfbb200'
EXPECTED_COUNTS = {'train': 1775, 'valid': 357, 'test': 251}
SPLIT_KEYS = {'train': 'train', 'valid': 'val', 'test': 'test'}
DATASET_VERSION = 'v10'
DATASET_ZIP_SHA = '6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0'  # data/dataset-final.zip
WEIGHTS_ROOT = REPO / 'models' / 'hasil-training'  # tujuan hasil training ulang; models/final tidak pernah ditimpa

# Sel 7 notebook: test dikunci. Ubah ke True hanya setelah model dan ambang dipilih dari validasi.
LOCK_TEST_DECISION = False
TEST_CONF = 0.25  # ganti dengan ambang yang dipilih dari validasi


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def log(msg: str) -> None:
    print(msg, flush=True)


def check_cuda() -> bool:
    import torch
    ok = torch.cuda.is_available()
    log(f'python      : {platform.python_version()}')
    log(f'torch       : {torch.__version__} (CUDA build {torch.version.cuda})')
    log(f'cuda tersedia: {ok}')
    if ok:
        props = torch.cuda.get_device_properties(0)
        log(f'GPU         : {props.name}, VRAM {props.total_memory / 1024**3:.1f} GB')
    else:
        log('PERINGATAN: CUDA tidak terdeteksi. Pasang charger, mode kinerja, lalu cek nvidia-smi.')
    try:
        import ultralytics
        log(f'ultralytics : {ultralytics.__version__}')
    except ImportError:
        log('PERINGATAN: ultralytics belum terpasang di env ini.')
    return ok


def count_split(root: Path, split: str) -> dict:
    img_dir, lbl_dir = root / split / 'images', root / split / 'labels'
    imgs = {p.stem for p in img_dir.glob('*') if p.suffix.lower() in ('.jpg', '.jpeg', '.png')}
    lbls = {p.stem for p in lbl_dir.glob('*.txt')}
    empty = sum(1 for p in lbl_dir.glob('*.txt') if not p.read_text().strip())
    return dict(images=len(imgs), labels=len(lbls), no_label=len(imgs - lbls),
                orphan_label=len(lbls - imgs), empty_label=empty)


def check_data(data_dir: Path) -> bool:
    import yaml
    src = data_dir / 'data.yaml'
    if not src.exists():
        log(f'GAGAL: {src} tidak ada. Ekstrak dataset.zip ke {data_dir} dulu.')
        return False
    cfg = yaml.safe_load(src.read_text())
    log(f'data.yaml   : {src}')
    log(f'  kelas     : {cfg.get("names")}')
    ok = True
    for split, expected in EXPECTED_COUNTS.items():
        c = count_split(data_dir, split)
        match = c['images'] == expected and c['no_label'] == 0 and c['orphan_label'] == 0
        ok &= match
        log(f'  {split:<6}: {c["images"]} gambar, {c["labels"]} label, tanpa-label {c["no_label"]}, '
            f'label-yatim {c["orphan_label"]}, label-kosong {c["empty_label"]} '
            f'(harap {expected}) {"OK" if match else "TIDAK COCOK"}')
    return ok


def check_weights(weights: Path) -> bool:
    if not weights.exists():
        log(f'GAGAL: bobot {weights} tidak ada.')
        return False
    got = sha256(weights)
    ok = got == EXPECTED_WEIGHTS_SHA
    log(f'bobot awal  : {weights} SHA-256 {"OK" if ok else "TIDAK COCOK: " + got}')
    return ok


def write_run_yaml(data_dir: Path, base: Path) -> Path:
    """Salin data.yaml ke folder run dengan path absolut (data.yaml asli tidak diubah)."""
    lines = [l for l in (data_dir / 'data.yaml').read_text().splitlines() if not l.startswith('path:')]
    out = base / 'data.yaml'
    out.write_text('\n'.join([f'path: {data_dir.as_posix()}'] + lines) + '\n')
    return out


def is_oom(err: BaseException) -> bool:
    return 'out of memory' in str(err).lower() or type(err).__name__ == 'OutOfMemoryError'


def free_gpu() -> None:
    import gc
    import torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def batches_from(start: int) -> list[int]:
    out, b = [], start
    while b >= 2:
        out.append(b)
        b //= 2
    return out or [start]


def evaluate(weights: Path, yaml_path: Path, base: Path, name: str, args, split: str = 'val',
             conf: float = 0.001) -> dict:
    from ultralytics import YOLO
    for b in batches_from(args.val_batch):
        try:
            m = YOLO(str(weights)).val(data=str(yaml_path), split=split, imgsz=args.imgsz, batch=b,
                                       device=args.device, conf=conf, iou=0.6, workers=args.workers,
                                       project=str(base / 'eval'), name=name, exist_ok=True, plots=False)
            res = dict(precision=float(m.box.mp), recall=float(m.box.mr),
                       map50=float(m.box.map50), map50_95=float(m.box.map), batch=b)
            log(f'{name}: {res}')
            return res
        except Exception as e:  # noqa: BLE001
            if not is_oom(e):
                raise
            log(f'Kehabisan VRAM saat evaluasi batch {b}, mencoba batch lebih kecil.')
            free_gpu()
    raise RuntimeError('Evaluasi gagal di semua batch karena VRAM.')


def train(weights: Path, yaml_path: Path, base: Path, args) -> tuple[Path, int]:
    from ultralytics import YOLO
    for b in batches_from(args.batch):
        try:
            log(f'Mulai fine-tune: epochs {args.epochs}, patience {args.patience}, batch {b}, '
                f'workers {args.workers}, imgsz {args.imgsz}')
            model = YOLO(str(weights))
            model.train(data=str(yaml_path), epochs=args.epochs, patience=args.patience, imgsz=args.imgsz,
                        batch=b, device=args.device, workers=args.workers, seed=42, cache=False,
                        project=str(base / 'runs'), name=f'finetune-b{b}', exist_ok=False)
            return Path(model.trainer.save_dir), b
        except Exception as e:  # noqa: BLE001
            if not is_oom(e):
                raise
            log(f'Kehabisan VRAM pada batch {b}. Mengulang training dengan batch {b // 2}.')
            free_gpu()
    raise RuntimeError('Training gagal di semua batch karena VRAM.')


def resume_train(base: Path) -> tuple[Path, int]:
    from ultralytics import YOLO
    runs = sorted((base / 'runs').glob('finetune-b*'), key=lambda p: p.stat().st_mtime)
    if not runs or not (runs[-1] / 'weights' / 'last.pt').exists():
        raise SystemExit(f'Tidak ada weights/last.pt di {base / "runs"} untuk dilanjutkan.')
    run = runs[-1]
    log(f'Melanjutkan training dari {run / "weights" / "last.pt"}')
    model = YOLO(str(run / 'weights' / 'last.pt'))
    model.train(resume=True)
    return Path(model.trainer.save_dir), int(run.name.split('-b')[-1])


def package(base: Path, run: Path, run_id: str, yaml_path: Path) -> Path:
    out = base / f'hasil-{DATASET_VERSION}-{run_id}.zip'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in ['weights/best.pt', 'weights/last.pt', 'args.yaml', 'results.csv']:
            if (run / name).exists():
                z.write(run / name, 'finetune/' + name)
        z.write(base / 'summary.json', 'summary.json')
        z.write(yaml_path, 'data.yaml')
        for p in (base / 'eval').rglob('*.json'):
            z.write(p, 'eval/' + p.relative_to(base / 'eval').as_posix())
    return out


PLOT_FILES = ['BoxF1_curve.png', 'BoxPR_curve.png', 'BoxP_curve.png', 'BoxR_curve.png', 'confusion_matrix.png',
              'confusion_matrix_normalized.png', 'results.png', 'labels.jpg', 'val_batch0_labels.jpg',
              'val_batch0_pred.jpg', 'val_batch1_labels.jpg', 'val_batch1_pred.jpg']


def find_train_run(base: Path) -> Path:
    runs = sorted((base / 'runs').glob('finetune-b*'), key=lambda p: p.stat().st_mtime)
    runs = [r for r in runs if (r / 'weights' / 'best.pt').exists()]
    if not runs:
        raise SystemExit(f'Tidak ada weights/best.pt di {base / "runs"}.')
    return runs[-1]


def export_final(base: Path, run: Path, run_id: str) -> Path:
    """Salin artefak final ke models/hasil-training/p08-v10-local-<TANGGAL>/. Sumber di folder run tidak diubah.
    Folder tujuan yang sudah ada tidak pernah ditimpa: dipakai nama dengan run id."""
    dest = WEIGHTS_ROOT / f'p08-{DATASET_VERSION}-local-{run_id[:8]}'
    if dest.exists() and any(dest.iterdir()):
        dest = WEIGHTS_ROOT / f'p08-{DATASET_VERSION}-local-{run_id}'
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f'Folder tujuan {dest} sudah berisi file. Tidak ditimpa; periksa manual.')
    (dest / 'plots').mkdir(parents=True, exist_ok=True)
    pairs = [(run / 'weights' / 'best.pt', 'best.pt'),
             (base / f'hasil-{DATASET_VERSION}-{run_id}.zip', f'hasil-{DATASET_VERSION}-{run_id}.zip'),
             (base / 'summary.json', 'summary.json'), (base / 'data.yaml', 'data.yaml'),
             (run / 'results.csv', 'results.csv'), (run / 'args.yaml', 'args.yaml')]
    pairs += [(run / n, 'plots/' + n) for n in PLOT_FILES]
    lines = []
    for src, rel in pairs:
        if not src.exists():
            continue
        shutil.copy2(src, dest / rel)
        h_src, h_dst = sha256(src), sha256(dest / rel)
        if h_src != h_dst:
            raise SystemExit(f'Salinan {rel} tidak sama dengan sumbernya.')
        lines.append(f'{h_dst}  {rel}')
    (dest / 'SHA256SUMS.txt').write_text('\n'.join(lines) + '\n')
    s = json.loads((base / 'summary.json').read_text())
    tv, bv = s.get('tuned_val') or {}, s.get('baseline_val') or {}
    fmt = lambda d, k: f"{d[k]:.3f}" if isinstance(d.get(k), (int, float)) else '-'
    p = s.get('params', {})
    readme = f"""# Hasil training P08 {DATASET_VERSION} (GPU lokal, run {run_id})

Folder ini adalah **lokasi tetap** artefak final run `{run_id}`, dibuat otomatis oleh `training/train_baseline.py`.
Semua isi adalah **salinan**; sumber asli tetap di `training/runs/baseline/{run_id}/` dan tidak diubah.
Cek ulang hash: `sha256sum -c SHA256SUMS.txt` (Git Bash/WSL) atau `Get-FileHash` di PowerShell.

- Dataset: {DATASET_VERSION} (`data/dataset-final.zip`, SHA-256 `{DATASET_ZIP_SHA}`), split berbasis rekaman, train 1775 / valid 357 / test 251.
- Bobot awal: PeterHdd `models/pretrained/best.pt`, SHA-256 `{EXPECTED_WEIGHTS_SHA}`.
- `best.pt` hasil fine-tune: SHA-256 `{s.get('best_pt_sha256', '-')}`.
- Parameter: {p.get('epochs')} epoch, patience {p.get('patience')}, imgsz {p.get('imgsz')}, batch {p.get('batch')}, workers {p.get('workers')}, seed 42.

## Metrik (hanya validasi, 357 gambar)

| Model | Precision | Recall | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|
| Baseline PeterHdd | {fmt(bv, 'precision')} | {fmt(bv, 'recall')} | {fmt(bv, 'map50')} | {fmt(bv, 'map50_95')} |
| Fine-tune (`best.pt`) | {fmt(tv, 'precision')} | {fmt(tv, 'recall')} | {fmt(tv, 'map50')} | {fmt(tv, 'map50_95')} |

Catatan: validasi v10 berbeda dengan validasi v9 (v9 bocor dari train lewat rekaman D3), jadi angka v10 **tidak** bisa
dibandingkan langsung dengan angka v9. Data **test belum dibuka** (dikunci); angka ini bukan performa akhir.
"""
    (dest / 'README.md').write_text(readme, encoding='utf-8')
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--smoke', action='store_true', help='cek GPU, yaml, jumlah data; tanpa training')
    ap.add_argument('--data', type=Path, default=REPO / 'data' / 'dataset-final', help='folder hasil ekstrak dataset.zip')
    ap.add_argument('--weights', type=Path, default=REPO / 'models' / 'pretrained' / 'best.pt')
    ap.add_argument('--out', type=Path, default=HERE / 'runs' / 'baseline', help='folder induk hasil run')
    ap.add_argument('--epochs', type=int, default=30)
    ap.add_argument('--patience', type=int, default=8)
    ap.add_argument('--imgsz', type=int, default=640)
    ap.add_argument('--batch', type=int, default=8, help='batch awal; turun otomatis 8 -> 4 -> 2 bila VRAM habis')
    ap.add_argument('--val-batch', type=int, default=8)
    ap.add_argument('--workers', type=int, default=2, help='Windows: 0-2. Pakai 0 bila ada error DataLoader')
    ap.add_argument('--device', default='0')
    ap.add_argument('--resume', type=Path, help='folder run (runs\\<RUN_ID>) yang training-nya terputus')
    ap.add_argument('--skip-baseline', action='store_true', help='lewati evaluasi baseline PeterHdd')
    ap.add_argument('--export-only', type=Path, help='folder run yang sudah selesai: hanya salin hasil ke weights/')
    args = ap.parse_args()
    data_dir = args.data.resolve()

    if args.export_only:
        base = args.export_only.resolve()
        dest = export_final(base, find_train_run(base), base.name)
        log(f'Artefak final disalin ke: {dest}')
        return 0

    log('== 1. Cek perangkat ==')
    cuda_ok = check_cuda()
    log('== 2. Cek data dan bobot ==')
    data_ok = check_data(data_dir)
    weights_ok = check_weights(args.weights.resolve())

    if args.smoke:
        log('== SMOKE SELESAI (tanpa training) ==')
        log(f'CUDA {"OK" if cuda_ok else "BELUM"}, data {"OK" if data_ok else "BERMASALAH"}, '
            f'bobot {"OK" if weights_ok else "BERMASALAH"}')
        return 0 if (data_ok and weights_ok) else 1

    if not (data_ok and weights_ok):
        log('Berhenti: data atau bobot tidak sesuai. Jalankan --smoke dan periksa pesan di atas.')
        return 1
    if not cuda_ok and args.device != 'cpu':
        log('Berhenti: CUDA tidak tersedia. Training di CPU tidak disarankan.')
        return 1

    if args.resume:
        base = args.resume.resolve()
        run_id = base.name
        yaml_path = base / 'data.yaml'
        prev = json.loads((base / 'partial.json').read_text()) if (base / 'partial.json').exists() else {}
        baseline_val = prev.get('baseline_val')
        run, batch_used = resume_train(base)
    else:
        run_id = time.strftime('%Y%m%d-%H%M%S')
        base = args.out.resolve() / run_id
        base.mkdir(parents=True, exist_ok=False)
        yaml_path = write_run_yaml(data_dir, base)
        log(f'Folder run  : {base}')
        baseline_val = None
        if not args.skip_baseline:
            log('== 3. Baseline PeterHdd pada validasi ==')
            baseline_val = evaluate(args.weights.resolve(), yaml_path, base, 'baseline-val', args)
        (base / 'partial.json').write_text(json.dumps(dict(run_id=run_id, baseline_val=baseline_val), indent=1))
        log('== 4. Fine-tune ==')
        run, batch_used = train(args.weights.resolve(), yaml_path, base, args)
    log(f'Run training: {run}')

    log('== 5. Evaluasi tuned pada validasi (bukan test) ==')
    free_gpu()
    tuned_val = evaluate(run / 'weights' / 'best.pt', yaml_path, base, 'tuned-val', args)
    log(f'baseline {baseline_val}')
    log(f'tuned    {tuned_val}')
    summary = dict(run_id=run_id, host='laptop-local', dataset=DATASET_VERSION, dataset_zip_sha256=DATASET_ZIP_SHA,
                   baseline_val=baseline_val, tuned_val=tuned_val,
                   base_weights_sha256=EXPECTED_WEIGHTS_SHA,
                   best_pt_sha256=sha256(run / 'weights' / 'best.pt'),
                   params=dict(epochs=args.epochs, patience=args.patience, imgsz=args.imgsz,
                               batch=batch_used, workers=args.workers, seed=42))
    (base / 'summary.json').write_text(json.dumps(summary, indent=1))

    log('== 6. Simpan hasil ==')
    out = package(base, run, run_id, yaml_path)
    log(f'Hasil       : {out}')
    log(f'SHA-256 {sha256(out)}')
    log(f'best.pt     : {run / "weights" / "best.pt"}')

    log('== 7. Salin artefak final ke models/hasil-training/ ==')
    dest = export_final(base, run, run_id)
    log(f'LOKASI HASIL FINAL: {dest}')

    log('== 8. Evaluasi test ==')
    if LOCK_TEST_DECISION:
        evaluate(run / 'weights' / 'best.pt', yaml_path, base, 'tuned-test', args, split='test', conf=TEST_CONF)
    else:
        log('Test dikunci.')
    return 0


if __name__ == '__main__':  # wajib di Windows agar DataLoader workers tidak menjalankan ulang skrip
    sys.exit(main())
