import hashlib
import tempfile
import unittest
from pathlib import Path

from app.colab_readiness import audit_protocol_files


class ProtocolFileAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'video').write_bytes(b'video')
        (self.root / 'frame').write_bytes(b'frame')
        digest = lambda data: hashlib.sha256(data).hexdigest()
        self.videos = [{'source_id': 'v1', 'source_uri_or_private_reference': 'video',
                        'sha256': digest(b'video'), 'capture_group': 'trip', 'split': 'held-out'}]
        self.frames = [{'frame_id': 'f1', 'source_id': 'v1', 'image_path': 'frame',
                        'image_sha256': digest(b'frame')}]

    def test_protocol_fields_map_to_audits_and_bytes(self):
        result = audit_protocol_files(self.root, self.videos, self.frames)
        self.assertEqual(result, {'videos': 1, 'frames': 1})

    def test_rejects_dangling_and_duplicate_ids(self):
        self.frames[0]['source_id'] = 'missing'
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, self.videos, self.frames)
        self.frames[0]['source_id'] = 'v1'
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, self.videos, self.frames * 2)

    def test_rejects_frame_leakage_across_groups(self):
        (self.root / 'video2').write_bytes(b'video2')
        self.videos.append(dict(self.videos[0], source_id='v2', capture_group='other', split='calibration',
                                source_uri_or_private_reference='video2', sha256=hashlib.sha256(b'video2').hexdigest()))
        self.frames.append(dict(self.frames[0], frame_id='f2', source_id='v2'))
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, self.videos, self.frames)

    def test_rejects_hash_mismatch_and_path_escape(self):
        self.frames[0]['image_sha256'] = '0' * 64
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, self.videos, self.frames)
        self.frames[0]['image_path'] = '../outside'
        with self.assertRaises((ValueError, FileNotFoundError)):
            audit_protocol_files(self.root, self.videos, self.frames)

    def test_rejects_invalid_splits_and_empty_inputs(self):
        self.videos[0]['split'] = 'testt'
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, self.videos, self.frames)
        with self.assertRaises(ValueError):
            audit_protocol_files(self.root, [], [])


if __name__ == '__main__':
    unittest.main()


class NotebookContractTests(unittest.TestCase):
    def test_notebook_uses_protocol_fields_and_safe_gates(self):
        import ast
        import json
        book = json.loads((Path(__file__).resolve().parents[1] / 'notebooks/colab_readiness.ipynb').read_text())
        code = '\n'.join(''.join(cell['source']) for cell in book['cells'] if cell['cell_type'] == 'code')
        ast.parse(code)
        self.assertIn('audit_protocol_files', code)
        self.assertIn("['videos']", code)
        self.assertIn("['frames']", code)
        self.assertNotIn('def check_manifest', code)
        self.assertNotIn('def evaluate_approved_frames', code)
        for cell in book['cells']:
            if cell['cell_type'] == 'code':
                self.assertIsNone(cell['execution_count'])
                self.assertEqual(cell['outputs'], [])
