import numpy as np
import pytest

from app.pilot_onnx import postprocess, preprocess


RAW = np.array([[[4], [4], [4], [4], [.9]]], dtype=np.float32)


def test_preprocess_transform_round_trip():
    _, transform = preprocess(np.zeros((2, 4, 3), dtype=np.uint8), size=8)
    result = postprocess(RAW, transform)
    assert result[0][1] == pytest.approx((1, 0, 3, 2))


@pytest.mark.parametrize('index', range(6))
@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf')])
def test_reject_nonfinite_transform(index, value):
    transform = [2, 2, 0, 2, 4, 2]
    transform[index] = value
    with pytest.raises(ValueError, match='transform'):
        postprocess(RAW, transform)


@pytest.mark.parametrize('transform', [(1, 1, 0, 0, 4), (1, 1, -1, 0, 4, 4), (1, 1, 0, -1, 4, 4), (0, 1, 0, 0, 4, 4)])
def test_reject_invalid_transform(transform):
    with pytest.raises(ValueError, match='transform'):
        postprocess(RAW, transform)
