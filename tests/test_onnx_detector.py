from pathlib import Path

import numpy as np
import pytest

from app.contracts import Frame
from app.detector import ImageFrame, run_image_detector

MODEL = Path(__file__).resolve().parent.parent / 'models' / 'final' / 'best.onnx'
pytestmark = pytest.mark.skipif(not MODEL.is_file(), reason='exp1 ONNX not present')


def test_sha_mismatch_rejected():
    from app.onnx_detector import OnnxPotholeDetector
    with pytest.raises(ValueError):
        OnnxPotholeDetector(MODEL, expected_sha256='0' * 64)


def test_blank_frame_runs_and_returns_valid_detections():
    from app.onnx_detector import OnnxPotholeDetector
    detector = OnnxPotholeDetector(MODEL)
    frame = Frame(320, 240, 0, 0.0)
    out = run_image_detector(detector, ImageFrame(frame, np.full((240, 320, 3), 128, np.uint8).tobytes()), 0.25)
    assert detector.simulated is False
    assert all(d.frame == frame for d in out)
