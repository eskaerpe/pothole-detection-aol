"""Strict frame-metric input checks; not a provenance or approval validator."""
import json
import math
from pathlib import Path

from PIL import Image

from app.colab_readiness import _check_file, audit_protocol_files
from app.pilot_metrics import evaluate_frame, summarize


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _box(box, width, height):
    if not isinstance(box, list) or len(box) != 4 or not all(_number(v) for v in box):
        raise ValueError('box must contain four finite numbers')
    x1, y1, x2, y2 = box
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
        raise ValueError('box outside image or empty')
    return box


def evaluate_protocol(data_root, videos, frames, predictions, *, annotation_path,
                      annotation_sha256, model_path, model_sha256, model_class_id, annotation_class_id,
                      confidence, iou_threshold):
    """Evaluate supplied predictions; export must be the exact JSON frames list."""
    root = Path(data_root).resolve(strict=True)
    audit_protocol_files(root, videos, frames)
    _check_file(root, annotation_path, annotation_sha256)
    _check_file(root, model_path, model_sha256)
    with (root / annotation_path).open(encoding='utf-8') as stream:
        export = json.load(stream)
    if export != frames:
        raise ValueError('annotation export must match the supplied frame records')
    if type(model_class_id) is not int or model_class_id < 0 or type(annotation_class_id) is not int or model_class_id != annotation_class_id:
        raise ValueError('explicit nonnegative class IDs must match')
    if not _number(confidence) or not 0 <= confidence <= 1 or not _number(iou_threshold) or not 0 < iou_threshold <= 1:
        raise ValueError('invalid thresholds')
    if not isinstance(predictions, list):
        raise ValueError('predictions must be a list')
    by_id = {}
    for prediction in predictions:
        if not isinstance(prediction, dict) or prediction.get('frame_id') in by_id:
            raise ValueError('invalid or duplicate prediction frame')
        by_id[prediction.get('frame_id')] = prediction
    if set(by_id) != {frame['frame_id'] for frame in frames}:
        raise ValueError('predictions must cover exactly the declared frames')
    counts, excluded = [], {}
    for frame in frames:
        width, height = frame.get('width'), frame.get('height')
        if type(width) is not int or type(height) is not int or min(width, height) <= 0:
            raise ValueError('invalid dimensions')
        with Image.open(root / frame['image_path']) as image:
            if image.size != (width, height) or image.getexif().get(274, 1) != 1:
                raise ValueError('image dimensions or orientation mismatch')
        boxes = frame.get('boxes_xyxy')
        if not isinstance(boxes, list):
            raise ValueError('annotation boxes must be a list')
        targets = [_box(box, width, height) for box in boxes]
        status = frame.get('status')
        if status not in ('positive', 'negative', 'unassessable') or (status == 'positive') != bool(targets):
            raise ValueError('annotation status and boxes disagree')
        prediction = by_id[frame['frame_id']]
        if type(prediction.get('class_id')) is not int or prediction['class_id'] != model_class_id or not isinstance(prediction.get('boxes'), list):
            raise ValueError('prediction class or boxes invalid')
        selected = []
        for item in prediction['boxes']:
            if not isinstance(item, dict) or not _number(item.get('score')) or not 0 <= item['score'] <= 1:
                raise ValueError('invalid prediction score')
            box = _box(item.get('xyxy'), width, height)
            if item['score'] >= confidence:
                selected.append((item['score'], box))
        if status == 'unassessable':
            reason = frame.get('unassessable_reason')
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError('unassessable reason required')
            excluded[reason] = excluded.get(reason, 0) + 1
        else:
            counts.append(evaluate_frame(selected, targets, iou_threshold))
    return {**summarize(counts), 'assessable_frames': len(counts), 'excluded_by_reason': excluded}
