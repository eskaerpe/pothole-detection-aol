import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dataset_review_app as app


class WorkspaceRegressionTests(unittest.TestCase):
    def test_viewer_has_one_layout_without_height_caps(self):
        css = app.PAGE.split('<style>')[1].split('</style>')[0]
        self.assertEqual(css.count('.canvas{'), 2)
        self.assertNotIn('max-height:calc(', css)
        self.assertIn('function fitImage()', app.PAGE)
        self.assertIn('new ResizeObserver(fitImage)', app.PAGE)

    def test_queue_is_inline_below_viewer_and_directly_addressable(self):
        self.assertIn('<section id="review-queue"', app.PAGE)
        self.assertLess(app.PAGE.index('id="content"'), app.PAGE.index('id="review-queue"'))
        self.assertLess(app.PAGE.index('id="review-queue"'), app.PAGE.index('</main>'))
        self.assertNotIn('queue-drawer', app.PAGE)
        self.assertNotIn('queue-open', app.PAGE)
        self.assertNotIn('showModal()', app.PAGE)
        self.assertIn('.workstation{height:calc(100dvh - 36px)', app.PAGE)
        self.assertNotIn('.wrap{height:', app.PAGE)
        self.assertIn('id="grid-page-jump"', app.PAGE)
        self.assertIn('id="position"', app.PAGE)
        self.assertIn('function navigateTo(', app.PAGE)
        self.assertIn('function syncQueuePage()', app.PAGE)


if __name__ == '__main__':
    unittest.main()
