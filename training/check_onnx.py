"""P08 v10 exp1: cek konsistensi best.onnx vs best.pt pada gambar validasi (bukan test) + latensi CPU.

Dua tingkat perbandingan:
  A. Tensor mentah: input sama (preprocess aplikasi app/pilot_onnx.py) -> output [1,5,8400]
     dari PyTorch (CPU, FP32) vs onnxruntime CPUExecutionProvider. Laporkan selisih maksimum.
  B. Deteksi akhir: pipeline aplikasi (onnxruntime + app.pilot_onnx.preprocess/postprocess,
     conf 0.25, NMS iou 0.45 = default postprocess) vs Ultralytics `predict` pada best.pt
     (conf 0.25, iou 0.45). Deteksi dipasangkan per gambar dengan IoU >= 0.5.
Latensi: onnxruntime CPU, per gambar (preprocess + inference + postprocess), setelah 3 kali pemanasan.

Tidak ada training, tidak ada penulisan ke bobot. Gambar test DITOLAK.

Pemakaian (PowerShell, dari folder repo):
  .\\.venv-train\\Scripts\\python.exe training\\check_onnx.py --n 20
  .\\.venv-train\\Scripts\\python.exe training\\check_onnx.py --n 20 --latency-only   # tanpa torch
Butuh paket onnxruntime (CPU) di env yang dipakai; skrip tidak memasang apa pun.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = HERE.parent
ONNX_SHA = 'e4e658f3f1b29a197943ce8811b5beadcc05c85083826b7423ec03242fc9a9bf'
PT_SHA = '65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae'


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match(onnx_dets, pt_dets, thr=0.5):
    used, pairs = set(), []
    for score, box in sorted(onnx_dets, key=lambda d: -d[0]):
        best, bj = 0.0, -1
        for j, (_, pbox) in enumerate(pt_dets):
            if j not in used and iou(box, pbox) > best:
                best, bj = iou(box, pbox), j
        if best >= thr:
            used.add(bj)
            pairs.append((best, abs(score - pt_dets[bj][0])))
    return pairs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repo', type=Path, default=DEFAULT_REPO)
    ap.add_argument('--onnx', type=Path, default=None)
    ap.add_argument('--pt', type=Path, default=None)
    ap.add_argument('--images', type=Path, default=None, help='folder gambar validasi')
    ap.add_argument('--n', type=int, default=20, help='ambil tiap gambar ke-k agar tersebar, total n')
    ap.add_argument('--latency-only', action='store_true')
    ap.add_argument('--threads', type=int, default=0, help='intra_op_num_threads (0 = default ORT)')
    ap.add_argument('--out', type=Path, default=None, help='tulis ringkasan JSON (file baru)')
    args = ap.parse_args()

    repo = args.repo.resolve()
    sys.path.insert(0, str(repo))
    from app.pilot_onnx import preprocess, postprocess  # noqa: E402

    wdir = repo / 'models' / 'final'
    onnx_path = args.onnx or wdir / 'best.onnx'
    pt_path = args.pt or wdir / 'best.pt'
    img_dir = (args.images or repo / 'data' / 'dataset-final' / 'valid' / 'images').resolve()
    if 'test' in [p.lower() for p in img_dir.parts]:
        print('DITOLAK: folder gambar test tidak boleh dipakai di sini.')
        return 1
    files = sorted(p for p in img_dir.iterdir() if p.suffix.lower() in ('.jpg', '.jpeg', '.png'))
    step = max(1, len(files) // args.n) if len(files) > args.n else 1
    files = files[::step][:args.n]
    oh = sha256(onnx_path)
    print(f'onnx  : {onnx_path.name} SHA-256 {"OK" if oh == ONNX_SHA else "TIDAK COCOK " + oh}')

    import onnxruntime as ort
    so = ort.SessionOptions()
    if args.threads:
        so.intra_op_num_threads = args.threads
    sess = ort.InferenceSession(str(onnx_path), so, providers=['CPUExecutionProvider'])
    inp = sess.get_inputs()[0]
    out0 = sess.get_outputs()[0]
    print(f'input {inp.name} {inp.shape} {inp.type}; output {out0.name} {out0.shape}')

    torch_model = yolo = None
    if not args.latency_only:
        import torch
        from ultralytics import YOLO
        ph = sha256(pt_path)
        print(f'pt    : {pt_path.name} SHA-256 {"OK" if ph == PT_SHA else "TIDAK COCOK " + ph}')
        yolo = YOLO(str(pt_path))
        torch_model = YOLO(str(pt_path)).model.float().eval()

    rows, lat = [], []
    for i, f in enumerate(files):
        with Image.open(f) as im:
            rgb = np.asarray(im.convert('RGB'))
        # pemanasan untuk gambar pertama
        if i == 0:
            t0, _ = preprocess(rgb)
            for _ in range(3):
                sess.run(None, {inp.name: t0})
        s = time.perf_counter()
        tensor, tr = preprocess(rgb)
        raw = sess.run(None, {inp.name: tensor})[0]
        dets = postprocess(raw, tr, confidence=0.25, iou_threshold=0.45)
        lat.append((time.perf_counter() - s) * 1000)
        row = {'image': f.name, 'onnx_dets': len(dets), 'ms': round(lat[-1], 1)}
        if torch_model is not None:
            import torch
            with torch.no_grad():
                ref = torch_model(torch.from_numpy(tensor))
            ref = (ref[0] if isinstance(ref, (list, tuple)) else ref).numpy()
            row['raw_max_abs_diff'] = float(np.abs(ref - raw).max())
            row['raw_max_abs_diff_score'] = float(np.abs(ref[0, 4] - raw[0, 4]).max())
            # deteksi PyTorch lewat postprocess aplikasi yang sama (beda hanya runtime)
            pt_app = postprocess(ref, tr, confidence=0.25, iou_threshold=0.45)
            row['pt_appproc_dets'] = len(pt_app)
            row['same_runtime_pairs'] = len(match(dets, pt_app))
            # deteksi Ultralytics end-to-end (letterbox & NMS Ultralytics sendiri)
            r = yolo.predict(str(f), imgsz=640, conf=0.25, iou=0.45, device='cpu', verbose=False)[0]
            ul = [(float(c), tuple(map(float, b))) for b, c in zip(r.boxes.xyxy.tolist(), r.boxes.conf.tolist())]
            pairs = match(dets, ul)
            row.update({'ultra_dets': len(ul), 'pairs_iou50': len(pairs),
                        'mean_iou': round(statistics.mean(p[0] for p in pairs), 4) if pairs else None,
                        'max_conf_diff': round(max(p[1] for p in pairs), 4) if pairs else None})
        rows.append(row)
        print(row)

    summ = {'onnx_sha256': oh, 'images': len(rows), 'image_dir': str(img_dir),
            'latency_ms': {'mean': round(statistics.mean(lat), 1), 'median': round(statistics.median(lat), 1),
                           'p95': round(sorted(lat)[max(0, int(len(lat) * 0.95) - 1)], 1), 'min': round(min(lat), 1),
                           'max': round(max(lat), 1)},
            'env': {'python': platform.python_version(), 'onnxruntime': ort.__version__, 'numpy': np.__version__,
                    'platform': platform.platform(), 'cpu': platform.processor() or platform.machine(),
                    'logical_cpus': os.cpu_count(), 'intra_op_threads': args.threads or 'default'}}
    if torch_model is not None:
        summ['raw_max_abs_diff'] = max(r['raw_max_abs_diff'] for r in rows)
        summ['raw_max_abs_diff_score'] = max(r['raw_max_abs_diff_score'] for r in rows)
        summ['onnx_dets'] = sum(r['onnx_dets'] for r in rows)
        summ['pt_same_postprocess_dets'] = sum(r['pt_appproc_dets'] for r in rows)
        summ['same_postprocess_pairs'] = sum(r['same_runtime_pairs'] for r in rows)
        summ['ultralytics_dets'] = sum(r['ultra_dets'] for r in rows)
        summ['ultralytics_pairs_iou50'] = sum(r['pairs_iou50'] for r in rows)
        ious = [r['mean_iou'] for r in rows if r['mean_iou'] is not None]
        summ['ultralytics_mean_iou'] = round(statistics.mean(ious), 4) if ious else None
        cd = [r['max_conf_diff'] for r in rows if r['max_conf_diff'] is not None]
        summ['ultralytics_max_conf_diff'] = max(cd) if cd else None
    summ['rows'] = rows
    print(json.dumps({k: v for k, v in summ.items() if k != 'rows'}, indent=1))
    if args.out:
        with args.out.open('x', encoding='utf-8') as fh:
            json.dump(summ, fh, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
