"""Explicit YOLOv8 single-class ONNX tensor transforms for pilot use."""
import numpy as np
from PIL import Image


def preprocess(rgb, size=640):
    if not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3 or min(rgb.shape[:2]) < 1 or type(size) is not int or size < 1:
        raise ValueError('expected nonempty uint8 RGB and positive integer size')
    height, width = rgb.shape[:2]
    ratio = min(size / width, size / height)
    nw, nh = max(1, round(width * ratio)), max(1, round(height * ratio))
    left, top = (size - nw) // 2, (size - nh) // 2
    canvas = Image.new('RGB', (size, size), (114, 114, 114))
    canvas.paste(Image.fromarray(rgb).resize((nw, nh), Image.Resampling.BILINEAR), (left, top))
    tensor = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / np.float32(255)
    return tensor, (nw / width, nh / height, left, top, width, height)


def postprocess(raw, transform, confidence=0.25, iou_threshold=0.45):
    raw = np.asarray(raw)
    if raw.ndim != 3 or raw.shape[:2] != (1, 5) or not np.isfinite(raw).all():
        raise ValueError('expected finite [1, 5, N] output')
    if not 0 <= confidence <= 1 or not 0 <= iou_threshold <= 1:
        raise ValueError('thresholds must be in [0, 1]')
    try:
        sx, sy, left, top, width, height = transform
        valid = (all(np.isfinite(v) for v in (sx, sy, left, top, width, height))
                 and min(sx, sy, width, height) > 0 and min(left, top) >= 0)
    except (TypeError, ValueError):
        raise ValueError('invalid transform') from None
    if not valid:
        raise ValueError('invalid transform')
    rows = raw[0].T
    if np.any((rows[:, 4] < 0) | (rows[:, 4] > 1)):
        raise ValueError('invalid confidence')
    candidates = []
    for cx, cy, w, h, score in rows:
        if score < confidence or w <= 0 or h <= 0:
            continue
        x1 = float(np.clip((cx - w / 2 - left) / sx, 0, width))
        y1 = float(np.clip((cy - h / 2 - top) / sy, 0, height))
        x2 = float(np.clip((cx + w / 2 - left) / sx, 0, width))
        y2 = float(np.clip((cy + h / 2 - top) / sy, 0, height))
        if x1 < x2 and y1 < y2:
            candidates.append((float(score), (x1, y1, x2, y2)))
    candidates.sort(key=lambda x: -x[0])
    keep = []
    from app.pilot_metrics import box_iou
    for item in candidates:
        if all(box_iou(item[1], other[1]) <= iou_threshold for other in keep):
            keep.append(item)
    return keep
