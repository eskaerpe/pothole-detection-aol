"""Bounded private frame evidence; callers own authorization and publication."""

from dataclasses import replace

from app.detector import ImageFrame, run_image_detector
from app.video_processing import evidence_ppm


def detect_frame_evidence(image, adapter, threshold):
    """Detect on the supplied image and return bound detections with PPM bytes.

    The adapter is a trusted boundary: validation cannot prove its detections
    describe the supplied pixels. Frame metadata identity is not provenance.
    """
    if not isinstance(image, ImageFrame):
        raise ValueError('ImageFrame required')
    detections = run_image_detector(adapter, image, threshold)
    bound = tuple(replace(item, frame=image.metadata) for item in detections)
    return bound, evidence_ppm(image, bound)


def detect_and_save_frame_evidence(image, adapter, threshold, store):
    """Detect on the supplied image and save its evidence in one operation.

    Saving and any subsequent caller-side publication are not atomic; failures
    after saving can leave orphaned evidence that callers must manage.
    """
    if not isinstance(image, ImageFrame):
        raise ValueError('ImageFrame required')
    header = f'P6\n{image.metadata.width} {image.metadata.height}\n255\n'.encode('ascii')
    if len(header) + len(image.rgb) > store.max_bytes:
        raise ValueError('evidence exceeds store byte limit')
    bound, ppm = detect_frame_evidence(image, adapter, threshold)
    return bound, store.save(ppm)
