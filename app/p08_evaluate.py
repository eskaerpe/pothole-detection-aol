"""CPU-only validation; thresholds are explicitly supplied, never implied approval."""
import json
import platform
import importlib.metadata
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image
from app.p08_verify import verify, safe
from app.pilot_metrics import box_iou, evaluate_frame, summarize
from app.pilot_onnx import preprocess, postprocess


def create_session(model):
    import onnxruntime as ort
    return ort.InferenceSession(str(model), providers=['CPUExecutionProvider'])


def average_precision(frames, threshold):
    total = sum(len(frame['targets']) for frame in frames)
    if not total:
        return None
    ranked = sorted(((score, fi, pi, box) for fi, frame in enumerate(frames)
                     for pi, (score, box) in enumerate(frame['predictions'])),
                    key=lambda item: (-item[0], item[1], item[2]))
    matched = [set() for _ in frames]
    tp = fp = 0
    curve = []
    for _, fi, _, box in ranked:
        targets = frames[fi]['targets']
        candidates = [(box_iou(box, target), i) for i, target in enumerate(targets) if i not in matched[fi]]
        best = max(candidates, default=(0, -1), key=lambda item: item[0])
        if best[0] >= threshold:
            matched[fi].add(best[1])
            tp += 1
        else:
            fp += 1
        curve.append((tp / total, tp / (tp + fp)))
    return sum(max((p for r, p in curve if r >= point / 100), default=0) for point in range(101)) / 101


def provenance(session):
    def version(package):
        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            return None
    options = session.get_session_options() if hasattr(session, 'get_session_options') else None
    return {'python': sys.version, 'numpy': np.__version__, 'pillow': version('Pillow'),
            'onnxruntime': version('onnxruntime'), 'platform': platform.platform(),
            'cpu': platform.processor() or platform.machine(), 'logical_cpu_count': os.cpu_count(),
            'providers': session.get_providers() if hasattr(session, 'get_providers') else None,
            'session_options': {name: str(getattr(options, name, None)) for name in
                                ('intra_op_num_threads', 'inter_op_num_threads', 'execution_mode', 'graph_optimization_level')}}


def run(root, trusted_sha256, output, *, confidence, nms_iou, match_iou):
    root = Path(root).resolve(strict=True)
    release = verify(root, trusted_sha256)
    if not (0 <= confidence <= 1 and 0 <= nms_iou <= 1 and 0 < match_iou <= 1):
        raise ValueError('invalid thresholds')
    records = json.loads(safe(root, 'data/records.json').read_text())
    if not records or any(r.get('split') != 'valid' for r in records):
        raise ValueError('validation records required')
    for r in records:
        for kind in ('image', 'label'):
            name = 'data/' + r[kind]
            if not r[kind].startswith('valid/' + ('images/' if kind == 'image' else 'labels/')) or name not in release['files']:
                raise ValueError('record references unverified file')
    output = Path(output).resolve()
    if output == root or output.is_relative_to(root):
        raise ValueError('output must be outside release')
    session = create_session(safe(root, 'model/model.onnx'))
    output.mkdir(parents=True, exist_ok=False)
    (output / 'status.txt').write_text('incomplete\n')
    counts, frames = [], []
    started = time.perf_counter()
    for record in records:
        with Image.open(safe(root, 'data/' + record['image'])) as im:
            rgb = np.asarray(im.convert('RGB'))
        height, width = rgb.shape[:2]
        targets = []
        for line in safe(root, 'data/' + record['label']).read_text().splitlines():
            p = line.split()
            if len(p) != 5 or p[0] != '0':
                raise ValueError('invalid label class/schema')
            x, y, w, h = map(float, p[1:])
            targets.append(((x-w/2)*width, (y-h/2)*height, (x+w/2)*width, (y+h/2)*height))
        tensor, transform = preprocess(rgb)
        start = time.perf_counter()
        raw = session.run(None, {session.get_inputs()[0].name:tensor})[0]
        predictions = postprocess(raw, transform, confidence=confidence, iou_threshold=nms_iou)
        latency = time.perf_counter() - start
        result = evaluate_frame(predictions, targets, match_iou)
        counts.append(result)
        frames.append({'id':record['id'], 'dataset':record['dataset'], 'tp':result[0], 'fp':result[1], 'fn':result[2], 'inference_postprocess_seconds':latency, 'predictions':predictions, 'targets':targets})
    summary = summarize(counts)
    aps = [average_precision(frames, i / 100) for i in range(50, 100, 5)]
    summary.update({'release_sha256':trusted_sha256, 'dataset_manifest_sha256':release['dataset_manifest_sha256'], 'model_sha256':release['model_sha256'], 'split':'valid', 'frames':len(frames), 'excluded':0, 'thresholds':{'confidence':confidence, 'nms_iou':nms_iou, 'match_iou':match_iou}, 'runtime':platform.platform(), 'provider':'CPUExecutionProvider', 'provenance':provenance(session), 'metrics':{'ap50':aps[0], 'map50_95':sum(aps) / len(aps) if aps[0] is not None else None, 'ap_by_iou':dict(zip((f'{i / 100:.2f}' for i in range(50, 100, 5)), aps)), 'definition':'single-class global score ranking, per-image greedy unmatched IoU matching, 101-point interpolated precision; post-NMS predictions at configured confidence cutoff; ties use frame and prediction order; no COCO area/max-detection filtering'}, 'elapsed_seconds':time.perf_counter()-started, 'note':'Development-image evaluation only; AP is cutoff-dependent, not COCO-equivalent; class semantics and independence unverified; no acceptance claim.'})
    (output / 'frames.jsonl').write_text(''.join(json.dumps(frame) + '\n' for frame in frames))
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    (output / 'status.txt').write_text('complete\n')
    return summary
