#!/usr/bin/env python3
"""CPU-only candidate detections for annotation review, never ground truth."""
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw

from group_unlabeled_sources import classify

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / 'data'
MODEL = REPO / 'models/pretrained/best.onnx'
IMAGES = ROOT / 'dataset_3/train/images'
CONF = 0.25
IOU = 0.45
SIZE = 640


def letterbox(image):
    w, h = image.size
    ratio = min(SIZE / w, SIZE / h)
    nw, nh = max(1, round(w * ratio)), max(1, round(h * ratio))
    left, top = (SIZE - nw) // 2, (SIZE - nh) // 2
    canvas = Image.new('RGB', (SIZE, SIZE), (114, 114, 114))
    canvas.paste(image.resize((nw, nh), Image.Resampling.BILINEAR), (left, top))
    return canvas, (nw / w, nh / h, left, top)


def unmap(boxes, transform, width, height):
    sx, sy, left, top = transform
    boxes = boxes.copy()
    boxes[:, [0, 2]] = (boxes[:, [0, 2]] - left) / sx
    boxes[:, [1, 3]] = (boxes[:, [1, 3]] - top) / sy
    boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, width)
    boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, height)
    return boxes


def nms(boxes, scores, threshold):
    order = np.argsort(-scores, kind='stable')
    keep = []
    while len(order):
        i = order[0]
        keep.append(int(i))
        rest = order[1:]
        if not len(rest):
            break
        tl = np.maximum(boxes[i, :2], boxes[rest, :2])
        br = np.minimum(boxes[i, 2:], boxes[rest, 2:])
        inter = np.prod(np.maximum(br - tl, 0), axis=1)
        area = np.prod(np.maximum(boxes[:, 2:] - boxes[:, :2], 0), axis=1)
        union = area[i] + area[rest] - inter
        iou = np.divide(inter, union, out=np.zeros_like(inter), where=union > 0)
        order = rest[iou <= threshold]
    return keep


def tests():
    for w, h in [(640, 360), (528, 360), (259, 194), (1920, 1088), (640, 640)]:
        _, t = letterbox(Image.new('RGB', (w, h)))
        original = np.array([[1., 2., w - 3., h - 4.]])
        model = original.copy()
        model[:, [0, 2]] = model[:, [0, 2]] * t[0] + t[2]
        model[:, [1, 3]] = model[:, [1, 3]] * t[1] + t[3]
        np.testing.assert_allclose(unmap(model, t, w, h), original, atol=1e-5)
    boxes = np.array([[0., 0., 10., 10.], [1., 1., 9., 9.], [20., 20., 30., 30.]])
    assert nms(boxes, np.array([.9, .8, .7]), .45) == [0, 2]
    assert nms(boxes, np.array([.9, .8, .7]), .7) == [0, 1, 2]


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    tests()
    entries = []
    for p in sorted(IMAGES.iterdir()):
        if p.suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
            continue
        with Image.open(p) as im:
            dims = im.size
        entries.append((p, dims, classify(p.name)[0]))
    counts = Counter(g for _, _, g in entries)
    selected = {}
    for dims in sorted({d for _, d, _ in entries}):
        e = next(e for e in entries if e[1] == dims)
        selected[e[0]] = e
    for group, _ in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:10]:
        e = next(e for e in entries if e[2] == group)
        selected[e[0]] = e
    session = ort.InferenceSession(str(MODEL), providers=['CPUExecutionProvider'])
    if session.get_providers() != ['CPUExecutionProvider']:
        raise RuntimeError('CPU execution provider not exclusive')
    if session.get_inputs()[0].shape != [1, 3, 640, 640] or session.get_outputs()[0].shape != [1, 5, 8400]:
        raise RuntimeError('Unexpected model shape')
    out = ROOT / 'datasets' / ('dataset3-onnx-review-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
    out.mkdir(exist_ok=False)
    (out / 'previews').mkdir()
    rows = []
    for index, (path, dims, group) in enumerate(sorted(selected.values())):
        with Image.open(path) as source:
            image = source.convert('RGB')
        canvas, transform = letterbox(image)
        tensor = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
        raw = session.run(None, {session.get_inputs()[0].name: tensor})[0][0].T
        pred = raw[raw[:, 4] >= CONF]
        xywh = pred[:, :4]
        boxes = np.column_stack((xywh[:, 0] - xywh[:, 2] / 2, xywh[:, 1] - xywh[:, 3] / 2, xywh[:, 0] + xywh[:, 2] / 2, xywh[:, 1] + xywh[:, 3] / 2))
        boxes = unmap(boxes, transform, *dims)
        valid = (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
        boxes, scores = boxes[valid], pred[valid, 4]
        indices = nms(boxes, scores, IOU)
        detections = [{'class_id': 0, 'score': float(scores[i]), 'xyxy_pixels': [float(x) for x in boxes[i]]} for i in indices]
        preview = image.copy()
        draw = ImageDraw.Draw(preview)
        for d in detections:
            xy = d['xyxy_pixels']
            draw.rectangle(xy, outline='red', width=max(2, round(max(dims) / 320)))
            draw.text((xy[0], max(0, xy[1] - 12)), f"candidate {d['score']:.2f}", fill='yellow', stroke_width=1, stroke_fill='black')
        preview.thumbnail((960, 960))
        preview_name = f'previews/{index:03d}.jpg'
        preview.save(out / preview_name, quality=90)
        rows.append({'image': str(path.relative_to(ROOT)), 'image_sha256': digest(path), 'width': dims[0], 'height': dims[1], 'filename_group_candidate': group, 'letterbox_scale_xy_pad_left_top': transform, 'detections': detections, 'preview': preview_name})
    manifest = {'purpose': 'ANNOTATION REVIEW ONLY; predictions are not ground truth; do not use as final test', 'selection': 'lexicographically first image for each distinct size and for each of ten most frequent filename candidate groups; deduplicated; filename groups are not verified provenance', 'input_image_count': len(entries), 'selected_image_count': len(rows), 'model': str(MODEL.relative_to(REPO)), 'model_sha256': digest(MODEL), 'model_metadata': session.get_modelmeta().custom_metadata_map, 'providers': session.get_providers(), 'onnxruntime_version': ort.__version__, 'confidence_threshold_inclusive': CONF, 'nms_iou_threshold': IOU, 'nms': 'class-agnostic single-class, suppress IoU > threshold after clipping', 'preprocess': 'RGB PIL bilinear resize, centered 114 padding, float32 / 255, NCHW; actual rounded x/y resize scales', 'synthetic_tests': 'passed mapping round trips across 5 sizes and NMS overlap/disjoint cases', 'images': rows}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(out), 'images': len(rows), 'detections': sum(len(r['detections']) for r in rows), 'zero_detections': sum(not r['detections'] for r in rows), 'sizes': sorted({(r['width'], r['height']) for r in rows}), 'groups': len({r['filename_group_candidate'] for r in rows}), 'model_sha256': manifest['model_sha256']}))


if __name__ == '__main__':
    main()
