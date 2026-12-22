"""P08 v10 eksperimen 1 (exp1): resep training lebih teregularisasi dan lebih panjang, data v10 yang sama.

train_baseline.py (run v10 20261215-192511) tidak diubah; skrip ini hanya memakai fungsi bantunya (cek GPU,
cek data, cek bobot, evaluasi). Pemilihan model hanya berdasarkan validasi; test tetap terkunci.

Alasan (dari results.csv run v10 20261215-192511, 30 epoch):
  - mAP50 val naik cepat sampai sekitar epoch 12-16, lalu mendatar di 0,55-0,57 (epoch 16-30).
  - val/box_loss terendah di epoch 20 (1,660), lalu naik lagi ke 1,72-1,77, sementara train loss terus turun
    (cls 1,17 -> 0,94). Artinya bukan underfit; model mulai menghafal train (overfit ringan).
  - Jadi menambah epoch saja tidak cukup. Exp1 menambah regularisasi lewat augmentasi (mixup, skala lebih lebar)
    yang butuh epoch lebih banyak untuk konvergen, dengan patience sebagai rem, dan jadwal LR kosinus.
  - imgsz tetap 640: hanya 38 dari 491 kotak validasi yang sangat kecil (sisi < 5% gambar), sedangkan 800 px
    sekitar 1,6x lebih lambat dan berisiko kehabisan VRAM 8 GB. Diuji terpisah nanti bila perlu.
  - Yang SAMA dengan v10 agar adil: data v10, bobot awal PeterHdd, imgsz 640, batch 8, seed 42,
    optimizer auto (di ultralytics 8.4.7 = MuSGD lr0 0,002 selama iterasi <= 10000; 60 epoch = 1680 iterasi).

Perbedaan dengan v10 (lihat EXP1 di bawah): epochs 30->60, patience 8->15, cos_lr False->True,
  close_mosaic 10->15, mixup 0,0->0,15, scale 0,5->0,7.

Aturan keputusan (hanya validasi, 357 gambar): exp1 dipilih jika mAP50-95 val >= v10 + 0,010 dan mAP50 val
  tidak turun lebih dari 0,010. Selain itu tetap pakai v10. Kedua model dievaluasi ulang di run ini dengan kode
  dan pengaturan evaluasi yang sama (conf 0,001, iou 0,6).

Pemakaian (PowerShell, dari folder repo, venv .venv-train aktif):
  python training\\train_final.py --smoke     # cek saja, tanpa training
  python training\\train_final.py             # training exp1
  python training\\train_final.py --resume training\\runs\\final\\<RUN_ID>
  python training\\train_final.py --export-only training\\runs\\final\\<RUN_ID>

Hasil kerja: training\\runs\\final\\<RUN_ID>\\; artefak final: models\\hasil-training\\p08-v10-exp1-<TANGGAL>\\
(bila sudah berisi: models\\hasil-training\\p08-v10-exp1-<RUN_ID>\\; tidak pernah menimpa).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import train_baseline as tl  # noqa: E402  (fungsi bantu v10; tidak dimodifikasi)

REPO = tl.REPO
EXP_NAME = 'exp1'
RUN_PREFIX = f'p08-{tl.DATASET_VERSION}-{EXP_NAME}'

# Referensi v10 (run 20261215-192511), lokasi tetap.
REF_DIR = REPO / '_arsip' / 'weights' / 'p08-v10-local-20261215'
REF_BEST_SHA = '41b5a772ba0c233e7065264948ef4efcb5c3245029deb531b1757f0a6efc6e31'

# Hiperparameter exp1. Yang tidak disebut = default ultralytics, sama dengan run v10.
EXP1 = dict(epochs=60, patience=15, cos_lr=True, close_mosaic=15, mixup=0.15, scale=0.7)
V10_PARAMS = dict(epochs=30, patience=8, cos_lr=False, close_mosaic=10, mixup=0.0, scale=0.5)
DECISION_MIN_GAIN = 0.010  # mAP50-95 val
DECISION_MAX_MAP50_DROP = 0.010
NBS = 64  # nominal batch size ultralytics; iterasi = ceil(n_train / 64) * epochs
AUTO_OPT_LIMIT = 10000  # di atas ini optimizer auto berganti lr (0,01), jadi tidak sebanding dengan v10


def check_reference() -> Path | None:
    ref = REF_DIR / 'best.pt'
    if not ref.exists():
        tl.log(f'PERINGATAN: model referensi v10 {ref} tidak ada; perbandingan akan memakai angka summary saja.')
        return None
    got = tl.sha256(ref)
    ok = got == REF_BEST_SHA
    tl.log(f'referensi v10: {ref} SHA-256 {"OK" if ok else "TIDAK COCOK: " + got}')
    return ref if ok else None


def check_iterations(epochs: int) -> bool:
    it = -(-tl.EXPECTED_COUNTS['train'] // NBS) * epochs
    ok = it <= AUTO_OPT_LIMIT
    tl.log(f'iterasi optimizer: {it} ({"OK, optimizer auto sama dengan v10" if ok else "TERLALU BANYAK, lr auto berubah"})')
    return ok


def train(weights: Path, yaml_path: Path, base: Path, args) -> tuple[Path, int]:
    from ultralytics import YOLO
    for b in tl.batches_from(args.batch):
        try:
            tl.log(f'Mulai fine-tune exp1: {EXP1}, batch {b}, workers {args.workers}, imgsz {args.imgsz}')
            model = YOLO(str(weights))
            model.train(data=str(yaml_path), imgsz=args.imgsz, batch=b, device=args.device,
                        workers=args.workers, seed=42, cache=False, project=str(base / 'runs'),
                        name=f'finetune-b{b}', exist_ok=False, **EXP1)
            return Path(model.trainer.save_dir), b
        except Exception as e:  # noqa: BLE001
            if not tl.is_oom(e):
                raise
            tl.log(f'Kehabisan VRAM pada batch {b}. Mengulang training dengan batch {b // 2}.')
            tl.free_gpu()
    raise RuntimeError('Training gagal di semua batch karena VRAM.')


def decide(ref: dict | None, exp: dict) -> dict:
    if not ref:
        return dict(choice='belum bisa diputuskan', reason='metrik referensi v10 tidak tersedia')
    gain = exp['map50_95'] - ref['map50_95']
    d50 = exp['map50'] - ref['map50']
    win = gain >= DECISION_MIN_GAIN and d50 >= -DECISION_MAX_MAP50_DROP
    return dict(choice='exp1' if win else 'v10', delta_map50_95=round(gain, 4), delta_map50=round(d50, 4),
                rule=f'exp1 jika delta mAP50-95 >= {DECISION_MIN_GAIN} dan delta mAP50 >= -{DECISION_MAX_MAP50_DROP}')


def package(base: Path, run: Path, run_id: str, yaml_path: Path) -> Path:
    out = base / f'hasil-{tl.DATASET_VERSION}-{EXP_NAME}-{run_id}.zip'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in ['weights/best.pt', 'weights/last.pt', 'args.yaml', 'results.csv']:
            if (run / name).exists():
                z.write(run / name, 'finetune/' + name)
        z.write(base / 'summary.json', 'summary.json')
        z.write(yaml_path, 'data.yaml')
        for p in (base / 'eval').rglob('*.json'):
            z.write(p, 'eval/' + p.relative_to(base / 'eval').as_posix())
    return out


def export_final(base: Path, run: Path, run_id: str) -> Path:
    """Salin artefak final ke models/hasil-training/p08-v10-exp1-<TANGGAL>/ dengan cek hash. Tidak pernah menimpa."""
    dest = tl.WEIGHTS_ROOT / f'{RUN_PREFIX}-{run_id[:8]}'
    if dest.exists() and any(dest.iterdir()):
        dest = tl.WEIGHTS_ROOT / f'{RUN_PREFIX}-{run_id}'
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f'Folder tujuan {dest} sudah berisi file. Tidak ditimpa; periksa manual.')
    (dest / 'plots').mkdir(parents=True, exist_ok=True)
    zname = f'hasil-{tl.DATASET_VERSION}-{EXP_NAME}-{run_id}.zip'
    pairs = [(run / 'weights' / 'best.pt', 'best.pt'), (base / zname, zname),
             (base / 'summary.json', 'summary.json'), (base / 'data.yaml', 'data.yaml'),
             (run / 'results.csv', 'results.csv'), (run / 'args.yaml', 'args.yaml')]
    pairs += [(run / n, 'plots/' + n) for n in tl.PLOT_FILES]
    lines = []
    for src, rel in pairs:
        if not src.exists():
            continue
        if (dest / rel).exists():
            raise SystemExit(f'{dest / rel} sudah ada. Tidak ditimpa.')
        shutil.copy2(src, dest / rel)
        if tl.sha256(src) != tl.sha256(dest / rel):
            raise SystemExit(f'Salinan {rel} tidak sama dengan sumbernya.')
        lines.append(f'{tl.sha256(dest / rel)}  {rel}')
    (dest / 'SHA256SUMS.txt').write_text('\n'.join(lines) + '\n')
    s = json.loads((base / 'summary.json').read_text())
    rv, ev, dec = s.get('ref_v10_val') or {}, s.get('tuned_val') or {}, s.get('decision') or {}
    fmt = lambda d, k: f"{d[k]:.3f}" if isinstance(d.get(k), (int, float)) else '-'
    p = s.get('params', {})
    readme = f"""# Hasil eksperimen P08 {tl.DATASET_VERSION} {EXP_NAME} (GPU lokal, run {run_id})

Lokasi tetap artefak final run `{run_id}`, dibuat otomatis oleh `training/train_final.py`.
Semua isi adalah **salinan**; sumber tetap di `training/runs/final/{run_id}/`.
Cek hash: `Get-FileHash` di PowerShell atau `sha256sum -c SHA256SUMS.txt`.

- Dataset: {tl.DATASET_VERSION} (`data/dataset-final.zip`, SHA-256 `{tl.DATASET_ZIP_SHA}`), train 1775 / valid 357 / test 251.
- Bobot awal: PeterHdd `models/pretrained/best.pt` (sama dengan v10), SHA-256 `{tl.EXPECTED_WEIGHTS_SHA}`.
- `best.pt` exp1: SHA-256 `{s.get('best_pt_sha256', '-')}`.
- Parameter exp1: {json.dumps(p)}
- Parameter v10 (pembanding): {json.dumps(V10_PARAMS)}, imgsz 640, batch 8, seed 42.

## Validasi (357 gambar; dievaluasi ulang di run ini dengan pengaturan sama)

| Model | Precision | Recall | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|
| v10 (`_arsip/weights/p08-v10-local-20261215/best.pt`) | {fmt(rv, 'precision')} | {fmt(rv, 'recall')} | {fmt(rv, 'map50')} | {fmt(rv, 'map50_95')} |
| exp1 (`best.pt`) | {fmt(ev, 'precision')} | {fmt(ev, 'recall')} | {fmt(ev, 'map50')} | {fmt(ev, 'map50_95')} |

Keputusan (aturan: {dec.get('rule', '-')}): **{dec.get('choice', '-')}**
(delta mAP50-95 {dec.get('delta_map50_95', '-')}, delta mAP50 {dec.get('delta_map50', '-')}).

Satu seed saja; selisih di bawah 0,01 dianggap sama. Data **test belum dibuka**; angka ini bukan performa akhir.
"""
    (dest / 'README.md').write_text(readme, encoding='utf-8')
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--smoke', action='store_true', help='cek GPU, data, bobot, referensi v10; tanpa training')
    ap.add_argument('--data', type=Path, default=REPO / 'data' / 'dataset-final')
    ap.add_argument('--weights', type=Path, default=REPO / 'models' / 'pretrained' / 'best.pt')
    ap.add_argument('--out', type=Path, default=HERE / 'runs' / 'final', help='folder induk hasil run exp1')
    ap.add_argument('--imgsz', type=int, default=640)
    ap.add_argument('--batch', type=int, default=8, help='batch awal; turun otomatis 8 -> 4 -> 2 bila VRAM habis')
    ap.add_argument('--val-batch', type=int, default=8)
    ap.add_argument('--workers', type=int, default=2, help='Windows: 0-2. Pakai 0 bila ada error DataLoader')
    ap.add_argument('--device', default='0')
    ap.add_argument('--resume', type=Path, help='folder run exp1 (runs-exp1\\<RUN_ID>) yang terputus')
    ap.add_argument('--export-only', type=Path, help='folder run exp1 yang selesai: hanya salin ke models/hasil-training/')
    args = ap.parse_args()
    data_dir = args.data.resolve()

    if args.export_only:
        base = args.export_only.resolve()
        dest = export_final(base, tl.find_train_run(base), base.name)
        tl.log(f'Artefak final disalin ke: {dest}')
        return 0

    tl.log(f'== 1. Cek perangkat (eksperimen {EXP_NAME}: {EXP1}) ==')
    cuda_ok = tl.check_cuda()
    tl.log('== 2. Cek data, bobot awal, referensi v10 ==')
    data_ok = tl.check_data(data_dir)
    weights_ok = tl.check_weights(args.weights.resolve())
    ref_pt = check_reference()
    it_ok = check_iterations(EXP1['epochs'])
    free_gb = shutil.disk_usage(REPO).free / 1024**3
    tl.log(f'sisa disk   : {free_gb:.1f} GB (exp1 butuh sekitar 0,2 GB)')

    if args.smoke:
        tl.log('== SMOKE SELESAI (tanpa training) ==')
        tl.log(f'CUDA {"OK" if cuda_ok else "BELUM"}, data {"OK" if data_ok else "BERMASALAH"}, '
               f'bobot {"OK" if weights_ok else "BERMASALAH"}, referensi v10 {"OK" if ref_pt else "BERMASALAH"}')
        return 0 if (data_ok and weights_ok and ref_pt and it_ok) else 1

    if not (data_ok and weights_ok and it_ok):
        tl.log('Berhenti: data, bobot atau jumlah iterasi tidak sesuai. Jalankan --smoke dulu.')
        return 1
    if free_gb < 1.0:
        tl.log('Berhenti: sisa disk kurang dari 1 GB.')
        return 1
    if not cuda_ok and args.device != 'cpu':
        tl.log('Berhenti: CUDA tidak tersedia. Training di CPU tidak disarankan.')
        return 1

    if args.resume:
        base = args.resume.resolve()
        run_id = base.name
        yaml_path = base / 'data.yaml'
        prev = json.loads((base / 'partial.json').read_text()) if (base / 'partial.json').exists() else {}
        ref_val = prev.get('ref_v10_val')
        run, batch_used = tl.resume_train(base)
    else:
        run_id = time.strftime('%Y%m%d-%H%M%S')
        base = args.out.resolve() / run_id
        base.mkdir(parents=True, exist_ok=False)
        yaml_path = tl.write_run_yaml(data_dir, base)
        tl.log(f'Folder run  : {base}')
        ref_val = None
        if ref_pt:
            tl.log('== 3. Evaluasi ulang model v10 pada validasi (referensi) ==')
            ref_val = tl.evaluate(ref_pt, yaml_path, base, 'ref-v10-val', args)
        (base / 'partial.json').write_text(json.dumps(dict(run_id=run_id, ref_v10_val=ref_val), indent=1))
        tl.log('== 4. Fine-tune exp1 ==')
        run, batch_used = train(args.weights.resolve(), yaml_path, base, args)
    tl.log(f'Run training: {run}')

    tl.log('== 5. Evaluasi exp1 pada validasi (bukan test) ==')
    tl.free_gpu()
    tuned_val = tl.evaluate(run / 'weights' / 'best.pt', yaml_path, base, 'exp1-val', args)
    decision = decide(ref_val, tuned_val)
    tl.log(f'v10  {ref_val}')
    tl.log(f'exp1 {tuned_val}')
    tl.log(f'KEPUTUSAN (validasi): {decision}')
    summary = dict(run_id=run_id, host='laptop-local', dataset=tl.DATASET_VERSION, experiment=EXP_NAME,
                   dataset_zip_sha256=tl.DATASET_ZIP_SHA, ref_v10_val=ref_val, tuned_val=tuned_val,
                   decision=decision, base_weights_sha256=tl.EXPECTED_WEIGHTS_SHA,
                   ref_v10_best_sha256=REF_BEST_SHA, best_pt_sha256=tl.sha256(run / 'weights' / 'best.pt'),
                   params=dict(**EXP1, imgsz=args.imgsz, batch=batch_used, workers=args.workers, seed=42),
                   v10_params=V10_PARAMS)
    (base / 'summary.json').write_text(json.dumps(summary, indent=1))

    tl.log('== 6. Simpan hasil ==')
    out = package(base, run, run_id, yaml_path)
    tl.log(f'Hasil       : {out}')
    tl.log(f'SHA-256 {tl.sha256(out)}')

    tl.log('== 7. Salin artefak final ke models/hasil-training/ ==')
    dest = export_final(base, run, run_id)
    tl.log(f'LOKASI HASIL FINAL: {dest}')

    tl.log('== 8. Evaluasi test ==')
    tl.log('Test dikunci.')
    return 0


if __name__ == '__main__':  # wajib di Windows agar DataLoader workers tidak menjalankan ulang skrip
    sys.exit(main())
