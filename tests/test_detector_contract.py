import pytest

from app.contracts import Detection, Frame, DetectorOutputError, FrameSequence, validate_detections


def test_frame_sequence_requires_increasing_index_and_nondecreasing_timestamp():
    seq = FrameSequence()
    seq.accept(Frame(10, 10, 0, 0))
    seq.accept(Frame(10, 10, 1, 0))
    with pytest.raises(ValueError):
        seq.accept(Frame(10, 10, 1, 1))
    with pytest.raises(ValueError):
        seq.accept(Frame(10, 10, 2, -0.1))
    with pytest.raises(ValueError):
        seq.accept(Frame(10, 10, 0, 0))


def test_frame_sequence_rejects_timestamp_regression_without_advancing():
    seq = FrameSequence()
    seq.accept(Frame(10, 10, 2, 100))
    with pytest.raises(ValueError):
        seq.accept(Frame(10, 10, 3, 99))
    seq.accept(Frame(10, 10, 3, 100))


def test_detector_output_is_bound_to_requested_frame_and_threshold_inclusive():
    frame = Frame(10, 10, 0, 0)
    hit = Detection(frame, 'pothole', 0.5, (0, 0, 1, 1))
    assert validate_detections(frame, [hit], 0.5) == (hit,)
    assert validate_detections(frame, [hit], 0.6) == ()
    with pytest.raises(DetectorOutputError):
        validate_detections(Frame(10, 10, 1, 1), [hit], 0.5)
    with pytest.raises(DetectorOutputError):
        validate_detections(frame, [object()], 0.5)


@pytest.mark.parametrize('value', [True, float('nan'), -1, 2])
def test_threshold_must_be_finite_probability(value):
    with pytest.raises(ValueError):
        validate_detections(Frame(10, 10, 0, 0), [], value)


@pytest.mark.parametrize('field', ['timestamp', 'confidence', 'box'])
def test_boolean_is_not_a_numeric_detector_value(field):
    with pytest.raises(ValueError):
        frame = Frame(10, 10, 0, True if field == 'timestamp' else 0)
        Detection(frame, 'pothole', True if field == 'confidence' else 0.5,
                  (False, 0, 1, 1) if field == 'box' else (0, 0, 1, 1))
