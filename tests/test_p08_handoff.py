import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import p08_handoff as handoff


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        (self.data / 'valid/images').mkdir(parents=True)
        (self.data / 'valid/labels').mkdir(parents=True)
        from PIL import Image
        Image.new('RGB', (10, 10)).save(self.data / 'valid/images/a.png')
        (self.data / 'valid/labels/a.txt').write_text('0 0.5 0.5 0.4 0.4\n')
        self.model = self.root / 'model.onnx'
        self.model.write_bytes(b'fixture model')
        self.manifest = self.data / 'manifest.json'
        self.manifest.write_text(json.dumps({'items': [{'id':'a','split':'valid','dataset':'fixture','image':'valid/images/a.png','label':'valid/labels/a.txt','image_sha256':sha(self.data / 'valid/images/a.png'),'label_sha256':sha(self.data / 'valid/labels/a.txt')}]}))
        self.out = self.root / 'release'

    def build(self):
        return handoff.build(self.data, self.model, self.out, sha(self.manifest), sha(self.model), 'revision-fixture')

    def test_release_portable_and_tamper_detected(self):
        digest = self.build()
        self.assertEqual(handoff.verify(self.out, digest)['split'], 'valid')
        result = subprocess.run([sys.executable, str(self.out / 'verify.py'), str(self.out), digest], cwd='/', capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.out / 'data/valid/labels/a.txt').write_text('corrupt')
        with self.assertRaises(ValueError): handoff.verify(self.out, digest)

    def test_unlisted_importable_files_are_rejected(self):
        digest = self.build()
        extra = self.out / 'app/pilot_onnx/__init__.py'
        extra.parent.mkdir()
        extra.write_text("raise RuntimeError('unverified code ran')\n")
        with self.assertRaisesRegex(ValueError, 'unlisted'):
            handoff.verify(self.out, digest)
        result = subprocess.run([sys.executable, str(self.out / 'verify.py'), str(self.out), digest], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unlisted', result.stderr)

    def test_unlisted_bytecode_is_rejected(self):
        digest = self.build()
        cache = self.out / 'app/__pycache__'
        cache.mkdir()
        (cache / 'pilot_onnx.cpython-311.pyc').write_bytes(b'unverified')
        with self.assertRaisesRegex(ValueError, 'unlisted'):
            handoff.verify(self.out, digest)

    def test_notebook_disables_bytecode_and_rejects_preloaded_app(self):
        notebook = json.loads((ROOT / 'notebooks/p08_validation_cpu.ipynb').read_text())
        code = ''.join(notebook['cells'][3]['source'])
        self.assertIn('sys.dont_write_bytecode = True', code)
        self.assertIn("'app' in sys.modules", code)

    def test_output_symlink_into_release_rejected_before_session(self):
        digest = self.build()
        from app import p08_evaluate
        link = self.root / 'release-link'
        link.symlink_to(self.out, target_is_directory=True)
        with patch.object(p08_evaluate, 'create_session') as session:
            with self.assertRaisesRegex(ValueError, 'outside release'):
                p08_evaluate.run(self.out, digest, link / 'results', confidence=0.5, nms_iou=0.5, match_iou=0.5)
            session.assert_not_called()

    def test_manifest_digest_and_path_traversal_rejected(self):
        with self.assertRaises(ValueError): handoff.build(self.data, self.model, self.out, '0'*64, sha(self.model), 'rev')
        record = json.loads(self.manifest.read_text())
        record['items'][0]['image'] = '../model.onnx'
        self.manifest.write_text(json.dumps(record))
        with self.assertRaises(ValueError): self.build()

    def test_wrong_class_and_test_split_rejected(self):
        (self.data / 'valid/labels/a.txt').write_text('1 0.5 0.5 0.4 0.4\n')
        with self.assertRaises(ValueError): self.build()
        with self.assertRaises(ValueError): handoff.load_records(self.data, [{'split':'test'}])

    def test_real_evaluation_wiring_and_artifacts(self):
        digest = self.build()
        from app import p08_evaluate
        class FakeSession:
            def run(self, *args):
                import numpy as np
                return [np.array([[[320],[320],[256],[256],[0.9]]], dtype=np.float32)]
            def get_inputs(self):
                return [type('Input', (), {'name':'images'})()]
        with patch.object(p08_evaluate, 'create_session', return_value=FakeSession()):
            summary = p08_evaluate.run(self.out, digest, self.root / 'results', confidence=0.2, nms_iou=0.45, match_iou=0.5)
        self.assertEqual((summary['tp'], summary['fp'], summary['fn']), (1, 0, 0))
        self.assertTrue((self.root / 'results/summary.json').is_file())
        self.assertTrue((self.root / 'results/frames.jsonl').is_file())
        self.assertIn('python', summary['provenance'])
        self.assertIn('numpy', summary['provenance'])
        self.assertIn('pillow', summary['provenance'])
        self.assertIn('onnxruntime', summary['provenance'])
        self.assertIn('session_options', summary['provenance'])
        self.assertIn('ap50', summary['metrics'])
        self.assertEqual((self.root / 'results/status.txt').read_text(), 'complete\n')

    def test_average_precision_uses_global_confidence_ranking(self):
        from app.p08_evaluate import average_precision
        frames = [
            {'targets': [(0, 0, 10, 10)], 'predictions': [(0.8, (0, 0, 10, 10)), (0.7, (0, 0, 10, 10))]},
            {'targets': [(0, 0, 10, 10)], 'predictions': [(0.9, (20, 20, 30, 30)), (0.6, (0, 0, 10, 10))]},
        ]
        self.assertAlmostEqual(average_precision(frames, 0.5), 0.5)
        self.assertIsNone(average_precision([{'targets': [], 'predictions': []}], 0.5))
        self.assertEqual(average_precision([{'targets': [(0, 0, 1, 1)], 'predictions': []}], 0.5), 0)

    def test_failed_run_is_marked_incomplete(self):
        digest = self.build()
        from app import p08_evaluate
        class BrokenSession:
            def get_inputs(self):
                return [type('Input', (), {'name': 'images'})()]
            def run(self, *args):
                raise RuntimeError('inference failed')
        result = self.root / 'partial'
        with patch.object(p08_evaluate, 'create_session', return_value=BrokenSession()):
            with self.assertRaisesRegex(RuntimeError, 'inference failed'):
                p08_evaluate.run(self.out, digest, result, confidence=0.2, nms_iou=0.45, match_iou=0.5)
        self.assertEqual((result / 'status.txt').read_text(), 'incomplete\n')
        self.assertFalse((result / 'summary.json').exists())


if __name__ == '__main__': unittest.main()
