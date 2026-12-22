import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from app.pilot_protocol_adapter import evaluate_protocol


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ProtocolAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'video').write_bytes(b'video')
        (self.root / 'annotations').write_bytes(b'annotation export')
        (self.root / 'model').write_bytes(b'model')
        Image.new('RGB', (20, 10)).save(self.root / 'frame.png')
        self.videos = [dict(source_id='v', source_uri_or_private_reference='video', sha256=sha(self.root / 'video'), capture_group='g', split='held-out')]
        self.frames = [dict(frame_id='f', source_id='v', image_path='frame.png', image_sha256=sha(self.root / 'frame.png'), width=20, height=10, status='positive', boxes_xyxy=[[0, 0, 10, 10]])]
        self.predictions = [dict(frame_id='f', class_id=0, boxes=[dict(score=0.8, xyxy=[0, 0, 10, 10])])]
        self.kw = dict(annotation_path='annotations', annotation_sha256=sha(self.root / 'annotations'), model_path='model', model_sha256=sha(self.root / 'model'), model_class_id=0, annotation_class_id=0, confidence=0.5, iou_threshold=0.5)

    def run_adapter(self):
        (self.root / 'annotations').write_text(json.dumps(self.frames))
        if self.kw['annotation_sha256'] != '0' * 64:
            self.kw['annotation_sha256'] = sha(self.root / 'annotations')
        return evaluate_protocol(self.root, self.videos, self.frames, self.predictions, **self.kw)

    def test_counts_are_frame_level(self):
        result = self.run_adapter()
        self.assertEqual((result['tp'], result['fp'], result['fn']), (1, 0, 0))
        self.assertEqual(result['assessable_frames'], 1)

    def test_invalid_contracts(self):
        cases = [
            ('dimensions', lambda: self.frames[0].update(width=19)),
            ('coordinates', lambda: self.frames[0].update(boxes_xyxy=[[0, 0, 21, 10]])),
            ('status', lambda: self.frames[0].update(status='negative')),
            ('class', lambda: self.kw.update(model_class_id=1)),
            ('threshold', lambda: self.kw.update(iou_threshold=float('nan'))),
            ('hash', lambda: self.kw.update(annotation_sha256='0' * 64)),
            ('model hash', lambda: self.kw.update(model_sha256='0' * 64)),
            ('missing', lambda: self.predictions.clear()),
            ('duplicate', lambda: self.predictions.append(self.predictions[0])),
            ('prediction coordinates', lambda: self.predictions[0]['boxes'][0].update(xyxy=[-1, 0, 1, 1])),
        ]
        for name, change in cases:
            with self.subTest(name=name):
                self.setUp()
                change()
                with self.assertRaises(ValueError):
                    self.run_adapter()

    def test_unassessable_excluded_and_reason_required(self):
        self.frames[0].update(status='unassessable', boxes_xyxy=[], unassessable_reason='blur')
        self.assertEqual(self.run_adapter()['excluded_by_reason'], {'blur': 1})
        self.frames[0]['unassessable_reason'] = ''
        with self.assertRaises(ValueError):
            self.run_adapter()

    def test_cross_split_content_rejected(self):
        (self.root / 'other').write_bytes(b'other')
        self.videos.append(dict(source_id='v2', source_uri_or_private_reference='other', sha256=sha(self.root / 'other'), capture_group='g', split='calibration'))
        with self.assertRaises(ValueError):
            self.run_adapter()
