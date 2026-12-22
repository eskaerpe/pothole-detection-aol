from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    index: int
    timestamp_ms: float

    def __post_init__(self):
        if any(type(value) is not int for value in (self.width, self.height, self.index)):
            raise ValueError('frame dimensions and index must be integers')
        if self.width <= 0 or self.height <= 0 or self.index < 0:
            raise ValueError('invalid frame dimensions or index')
        if type(self.timestamp_ms) not in (int, float) or not math.isfinite(self.timestamp_ms) or self.timestamp_ms < 0:
            raise ValueError('invalid frame timestamp')


@dataclass(frozen=True)
class Detection:
    frame: Frame
    label: str
    confidence: float
    box: tuple[float, float, float, float]

    def __post_init__(self):
        if not isinstance(self.frame, Frame) or self.label != 'pothole':
            raise ValueError('invalid frame or class')
        if type(self.confidence) not in (int, float) or not math.isfinite(self.confidence) or not 0 <= self.confidence <= 1:
            raise ValueError('invalid confidence')
        if not isinstance(self.box, tuple) or len(self.box) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in self.box):
            raise ValueError('invalid box')
        x1, y1, x2, y2 = self.box
        if not (0 <= x1 < x2 <= self.frame.width and 0 <= y1 < y2 <= self.frame.height):
            raise ValueError('box is outside frame or empty')


class InvalidTransition(ValueError):
    pass


NO_REVIEW_TOKEN = '__no_review__'


_TRANSITIONS = {
    'selection': {'pending': {'selected', 'rejected'}, 'selected': {'pending'}, 'rejected': set()},
    'processing': {'queued': {'processing'}, 'processing': {'succeeded', 'failed', 'interrupted'}, 'succeeded': set(), 'failed': set(), 'interrupted': set()},
    'review': {
        'not_reviewed': {'confirmed', 'no_confirmed_finding', 'needs_further_inspection'},
        'confirmed': {'confirmed', 'no_confirmed_finding', 'needs_further_inspection'},
        'no_confirmed_finding': {'confirmed', 'no_confirmed_finding', 'needs_further_inspection'},
        'needs_further_inspection': {'confirmed', 'no_confirmed_finding', 'needs_further_inspection'},
    },
}


def transition(dimension: str, source: str, target: str) -> str:
    if target not in _TRANSITIONS.get(dimension, {}).get(source, set()):
        raise InvalidTransition(f'invalid {dimension} transition: {source} -> {target}')
    return target


@dataclass(frozen=True)
class AttemptProvenance:
    report_id: str
    batch_id: str
    attempt_id: str
    model_id: str
    weights_id: str
    config_id: str
    dataset_id: str
    sampling_policy: str

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() for value in vars(self).values()):
            raise ValueError('provenance identities and sampling policy are required')


class DetectorError(Exception):
    pass


class DetectorOutputError(DetectorError, ValueError):
    pass


class FrameSequence:
    def __init__(self):
        self._last = None

    def accept(self, frame: Frame):
        if not isinstance(frame, Frame):
            raise ValueError('expected Frame')
        if self._last is not None and (frame.index <= self._last.index or frame.timestamp_ms < self._last.timestamp_ms):
            raise ValueError('frames must have increasing indices and nondecreasing timestamps')
        self._last = frame


def validate_detections(frame: Frame, detections, threshold: float):
    if not isinstance(frame, Frame):
        raise ValueError('expected Frame')
    if type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError('invalid threshold')
    try:
        output = tuple(detections)
    except TypeError as exc:
        raise DetectorOutputError('detector output must be iterable') from exc
    except DetectorError:
        raise
    except Exception as exc:
        raise DetectorError('detector adapter failed while producing output') from exc
    if any(not isinstance(item, Detection) or item.frame != frame for item in output):
        raise DetectorOutputError('invalid detection or frame reference')
    return tuple(item for item in output if item.confidence >= threshold)
