"""Real YOLOv8/YOLO26 single-class ONNX detector (CPU) behind the ImageDetector boundary (P09-T01).

Output contract of the model: [1, 5, N] = (cx, cy, w, h, score) in letterboxed 640x640 pixels,
no NMS inside the graph. Pre/postprocess reuse app.pilot_onnx so the app and the P08 evaluation
share the same tensor transforms.
"""
import hashlib
import threading
from pathlib import Path

import numpy as np

from app.contracts import Detection, DetectorError
from app.detector import ImageFrame
from app.pilot_onnx import postprocess, preprocess


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read_sidecar_sha256(model_path):
    """Read '<hex>  best.onnx' from '<model>.sha256' when present, else None."""
    sidecar = Path(str(model_path) + '.sha256')
    if not sidecar.is_file():
        return None
    token = sidecar.read_text(encoding='utf-8').split()
    return token[0].lower() if token else None


class OnnxPotholeDetector:
    simulated = False

    def __init__(self, model_path, *, expected_sha256=None, confidence=0.25, nms_iou=0.45,
                 input_size=640, intra_op_threads=0):
        import onnxruntime as ort
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f'ONNX model not found: {path}')
        self.model_path = path
        self.sha256 = file_sha256(path)
        expected = (expected_sha256 or read_sidecar_sha256(path))
        if expected and expected.lower() != self.sha256:
            raise ValueError(f'ONNX SHA-256 mismatch: expected {expected.lower()}, got {self.sha256}')
        if not 0 <= confidence <= 1 or not 0 <= nms_iou <= 1:
            raise ValueError('confidence and nms_iou must be in [0, 1]')
        self.confidence = float(confidence)
        self.nms_iou = float(nms_iou)
        self.input_size = int(input_size)
        options = ort.SessionOptions()
        if intra_op_threads:
            options.intra_op_num_threads = int(intra_op_threads)
        self._session = ort.InferenceSession(str(path), sess_options=options,
                                             providers=['CPUExecutionProvider'])
        self._input = self._session.get_inputs()[0].name
        self._lock = threading.Lock()

    def detect(self, image: ImageFrame):
        meta = image.metadata
        try:
            rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(meta.height, meta.width, 3)
            tensor, transform = preprocess(rgb, self.input_size)
            with self._lock:
                raw = self._session.run(None, {self._input: tensor})[0]
            boxes = postprocess(raw, transform, confidence=self.confidence, iou_threshold=self.nms_iou)
            return [Detection(meta, 'pothole', min(1.0, max(0.0, score)),
                              tuple(float(v) for v in box)) for score, box in boxes]
        except DetectorError:
            raise
        except Exception as exc:
            raise DetectorError('onnx detector failed') from exc
