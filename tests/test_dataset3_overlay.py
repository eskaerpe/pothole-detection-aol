import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import dataset_review_app as app


class Dataset3OverlayTests(unittest.TestCase):
    def test_real_source_labels(self):
        labels = ROOT / 'data' / 'dataset_3' / 'train' / 'labels'
        single = labels / '-3-Car-Cam_-Pothole-South-Rd-is-in-disrepair-in-so-many-places-_mp4-0011_jpg.rf.f556448227eb674eee306469b26b4abe.txt'
        multiple = labels / '0001_jpg.rf.a156669c141654a3cb846c9daebfc75d.txt'
        empty = labels / 'British-Road-Overrun-With-Potholes_mp4-0005_jpg.rf.71d94494f2028f71f5a837f0ba5ce31b.txt'
        self.assertEqual(len(app._parse_d3_label(single)['boxes']), 1)
        result = app._parse_d3_label(multiple)
        self.assertEqual(result['label_status'], 'valid')
        self.assertEqual(len(result['boxes']), 3)
        self.assertAlmostEqual(result['boxes'][0]['x'], 0.39921875 - 0.2578125 / 2)
        self.assertAlmostEqual(result['boxes'][0]['y'], 0.65390625 - 0.1671875 / 2)
        self.assertEqual(app._parse_d3_label(empty)['label_status'], 'empty')

    def test_invalid_missing_and_partial_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'label.txt'
            self.assertEqual(app._parse_d3_label(path)['label_status'], 'missing')
            path.write_text('0 0.5 0.5 0.2 0.4\n0 nan 0.5 0.1 0.1\n0 0.1 0.1 0.5 0.5\nwrong\n')
            result = app._parse_d3_label(path)
            self.assertEqual(result['label_status'], 'malformed')
            self.assertEqual(result['invalid_lines'], [2, 3, 4])
            self.assertEqual(len(result['boxes']), 1)
            self.assertAlmostEqual(result['boxes'][0]['x'], .4)
            self.assertAlmostEqual(result['boxes'][0]['y'], .3)

    def test_missing_label_image_remains_reviewable(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            base = Path(tmp)
            (base / 'train/images').mkdir(parents=True)
            (base / 'train/images/missing.jpg').touch()
            with patch.object(app, 'D3', base), patch.object(app, 'ROOT', ROOT):
                items = app._items_d3()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['details']['label_status'], 'missing')


if __name__ == '__main__':
    unittest.main()
