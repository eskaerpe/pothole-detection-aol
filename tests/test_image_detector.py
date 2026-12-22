import pytest

from app.contracts import Detection, DetectorOutputError, Frame
from app.detector import ImageFrame, run_image_detector


def test_image_detector_binds_output_to_payload_and_threshold():
    frame = Frame(2, 1, 0, 0)
    image = ImageFrame(frame, bytes(6))
    class Adapter:
        simulated = True
        def detect(self, supplied):
            assert supplied is image
            return [Detection(frame, 'pothole', .5, (0, 0, 1, 1))]
    assert len(run_image_detector(Adapter(), image, .5)) == 1
    assert not run_image_detector(Adapter(), image, .6)
    class Wrong:
        def detect(self, supplied):
            return [Detection(Frame(2, 1, 1, 1), 'pothole', .9, (0, 0, 1, 1))]
    with pytest.raises(DetectorOutputError):
        run_image_detector(Wrong(), image, .5)
