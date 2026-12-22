"""Detector boundary and explicitly simulated, in-memory fixture adapter."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.contracts import DetectorError, Frame, validate_detections


@dataclass(frozen=True)
class ImageFrame:
    metadata: Frame
    rgb: bytes

    def __post_init__(self):
        if not isinstance(self.metadata, Frame) or type(self.rgb) is not bytes:
            raise ValueError('frame metadata and immutable RGB bytes required')
        if len(self.rgb) != self.metadata.width * self.metadata.height * 3:
            raise ValueError('RGB byte length does not match frame dimensions')


@runtime_checkable
class ImageDetector(Protocol):
    simulated: bool

    def detect(self, image: ImageFrame):
        """Return detections bound to image metadata."""


@runtime_checkable
class DetectorAdapter(Protocol):
    simulated: bool

    def detect(self, frame: Frame):
        """Return detections for the supplied frame."""


class FixtureDetector:
    simulated = True

    def __init__(self, fixtures):
        self._fixtures = {index: tuple(items) for index, items in fixtures.items()}

    def detect(self, frame):
        return self._fixtures.get(frame.index, ())


def run_image_detector(adapter: ImageDetector, image: ImageFrame, threshold: float):
    if not isinstance(image, ImageFrame):
        raise ValueError('ImageFrame required')
    try:
        detections = adapter.detect(image)
    except DetectorError:
        raise
    except Exception as exc:
        raise DetectorError('detector adapter failed') from exc
    return validate_detections(image.metadata, detections, threshold)


def run_detector(adapter: DetectorAdapter, frame: Frame, threshold: float):
    try:
        detections = adapter.detect(frame)
    except DetectorError:
        raise
    except Exception as exc:
        raise DetectorError('detector adapter failed') from exc
    return validate_detections(frame, detections, threshold)
