"""Frame-local, confidence-ordered one-to-one bounding-box evaluation."""
import math


def _box(box):
    if len(box) != 4 or not all(math.isfinite(v) for v in box):
        raise ValueError('expected finite xyxy box')
    x1, y1, x2, y2 = box
    if x1 >= x2 or y1 >= y2:
        raise ValueError('empty box')
    return x1, y1, x2, y2


def box_iou(a, b):
    x1, y1, x2, y2 = _box(a)
    u1, v1, u2, v2 = _box(b)
    inter = max(0, min(x2, u2) - max(x1, u1)) * max(0, min(y2, v2) - max(y1, v1))
    return inter / ((x2 - x1) * (y2 - y1) + (u2 - u1) * (v2 - v1) - inter)


def evaluate_frame(predictions, targets, iou_threshold=0.5):
    if not 0 < iou_threshold <= 1:
        raise ValueError('IoU threshold must be in (0, 1]')
    targets = [_box(box) for box in targets]
    predictions = list(predictions)
    for score, box in predictions:
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError('invalid score')
        _box(box)
    available = set(range(len(targets)))
    tp = 0
    for _, box in sorted(predictions, key=lambda p: -p[0]):
        overlaps = [(box_iou(box, targets[i]), i) for i in sorted(available)]
        if overlaps:
            overlap, index = max(overlaps, key=lambda item: item[0])
            if overlap >= iou_threshold:
                available.remove(index)
                tp += 1
    return tp, len(predictions) - tp, len(available)


def summarize(results):
    tp = fp = fn = 0
    for counts in results:
        if len(counts) != 3 or any(type(n) is not int or n < 0 for n in counts):
            raise ValueError('expected nonnegative integer counts')
        a, b, c = counts
        tp += a
        fp += b
        fn += c
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return {'tp': tp, 'fp': fp, 'fn': fn, 'precision': precision, 'recall': recall, 'f1': f1}
