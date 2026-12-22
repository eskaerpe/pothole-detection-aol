import pytest

from app.contracts import Detection, DetectorError, DetectorOutputError, Frame
from app.detector import DetectorAdapter, FixtureDetector, run_detector


def test_fixture_adapter_returns_validated_thresholded_detections():
    frame = Frame(20, 10, 0, 0)
    low = Detection(frame, 'pothole', 0.2, (0, 0, 1, 1))
    high = Detection(frame, 'pothole', 0.5, (1, 1, 2, 2))
    adapter = FixtureDetector({0: [low, high]})
    assert isinstance(adapter, DetectorAdapter)
    assert adapter.simulated is True
    assert run_detector(adapter, frame, 0.5) == (high,)
    assert run_detector(adapter, Frame(20, 10, 1, 5), 0.5) == ()


def test_fixture_output_is_checked_against_requested_frame():
    original = Frame(20, 10, 0, 0)
    adapter = FixtureDetector({0: [Detection(original, 'pothole', 0.8, (0, 0, 1, 1))]})
    with pytest.raises(DetectorOutputError):
        run_detector(adapter, Frame(20, 10, 0, 1), 0.5)


def test_adapter_failures_are_distinct_from_invalid_output():
    class Broken:
        simulated = False
        def detect(self, frame):
            raise RuntimeError('backend failed')
    with pytest.raises(DetectorError) as exc:
        run_detector(Broken(), Frame(10, 10, 0, 0), 0.5)
    assert not isinstance(exc.value, DetectorOutputError)
    assert isinstance(exc.value.__cause__, RuntimeError)


def test_lazy_backend_failure_is_wrapped():
    class Broken:
        def detect(self, frame):
            yield Detection(frame, 'pothole', 0.8, (0, 0, 1, 1))
            raise RuntimeError('lazy backend failure')
    with pytest.raises(DetectorError) as exc:
        run_detector(Broken(), Frame(10, 10, 0, 0), 0.5)
    assert not isinstance(exc.value, DetectorOutputError)
    assert isinstance(exc.value.__cause__, RuntimeError)
