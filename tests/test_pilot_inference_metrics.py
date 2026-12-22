import numpy as np
import pytest

from app.pilot_onnx import preprocess, postprocess
from app.pilot_metrics import evaluate_frame, summarize


def test_preprocess_rgb_letterbox_and_transform():
    tensor, transform = preprocess(np.full((2, 4, 3), (255, 0, 0), dtype=np.uint8), size=8)
    assert tensor.shape == (1, 3, 8, 8)
    assert tensor.dtype == np.float32
    assert tensor[0, 0, 2, 0] == 1
    assert tensor[0, 1, 2, 0] == 0
    assert tensor[0, 0, 0, 0] == pytest.approx(114 / 255)
    assert transform == (2, 2, 0, 2, 4, 2)


def test_postprocess_confidence_nms_unletterbox_clipping():
    raw = np.array([[[4, 4, 0], [4, 4, 2], [4, 4, 4], [4, 4, 4], [.9, .8, .7]]], dtype=np.float32)
    detections = postprocess(raw, (2, 2, 0, 2, 4, 2), .25, .45)
    assert len(detections) == 2
    assert detections[0][0] == pytest.approx(.9)
    assert detections[0][1] == pytest.approx((1, 0, 3, 2))
    assert detections[1][1] == pytest.approx((0, 0, 1, 1))


def test_invalid_onnx_output_rejected():
    with pytest.raises(ValueError):
        postprocess(np.full((1, 5, 1), np.nan), (1, 1, 0, 0, 4, 4), .25, .45)


def test_matching_is_per_frame_one_to_one_and_counts_empty():
    result = evaluate_frame([(0.9, (0, 0, 10, 10)), (0.8, (0, 0, 10, 10))], [(0, 0, 10, 10), (20, 20, 30, 30)], .5)
    assert result == (1, 1, 1)
    assert evaluate_frame([], [], .5) == (0, 0, 0)
    assert summarize([result, (0, 2, 0)]) == {'tp': 1, 'fp': 3, 'fn': 1, 'precision': .25, 'recall': .5, 'f1': 1/3}
    assert summarize([])['precision'] is None
    assert summarize([])['recall'] is None
