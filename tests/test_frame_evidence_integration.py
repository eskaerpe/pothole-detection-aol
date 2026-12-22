import pytest

from app.contracts import Detection, DetectorError, Frame
from app.detector import ImageFrame, run_image_detector
import app.frame_evidence as frame_evidence
from app.frame_evidence import detect_and_save_frame_evidence
from app.private_evidence import PrivateEvidenceStore
from app.storage_quota import QuotaCoordinator, QuotaUnavailable


class Adapter:
    simulated = True

    def detect(self, image):
        return [Detection(image.metadata, 'pothole', .8, (0, 0, 2, 2))]


def test_frame_evidence_roundtrip_and_quota_failure(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    image = ImageFrame(Frame(2, 2, 3, 750), bytes(range(12)))
    expected = b'P6\n2 2\n255\n' + image.rgb
    with QuotaCoordinator(root, max_bytes=len(expected), max_entries=10) as quota:
        with PrivateEvidenceStore(root, max_bytes=len(expected), quota=quota) as store:
            detections, ref = detect_and_save_frame_evidence(image, Adapter(), .5, store)
            assert detections[0].frame is image.metadata
            assert store.read(ref) == expected
            with pytest.raises(QuotaUnavailable):
                detect_and_save_frame_evidence(image, Adapter(), .5, store)
            assert len(list(root.iterdir())) == 1


def test_detect_and_save_accepts_equal_adapter_metadata(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    image = ImageFrame(Frame(2, 2, 3, 750), bytes(range(12)))

    class EqualMetadataAdapter:
        simulated = True

        def detect(self, supplied):
            assert supplied is image
            return [Detection(Frame(2, 2, 3, 750), 'pothole', .8, (0, 0, 2, 2))]

    with PrivateEvidenceStore(root, max_bytes=100) as store:
        bound, ref = detect_and_save_frame_evidence(image, EqualMetadataAdapter(), .5, store)
        assert bound[0].frame is image.metadata
        assert store.read(ref) == b'P6\n2 2\n255\n' + image.rgb


def test_shared_metadata_does_not_authorize_cross_image_save(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    frame = Frame(2, 2, 3, 750)
    image = ImageFrame(frame, bytes(range(12)))
    other_image = ImageFrame(frame, bytes(12))

    class ImageSpecificAdapter:
        simulated = True

        def detect(self, supplied):
            assert supplied is image
            return [Detection(frame, 'pothole', .8, (0, 0, 2, 2))]

    detections = run_image_detector(ImageSpecificAdapter(), image, .5)
    assert detections[0].frame is other_image.metadata
    # There is no API accepting arbitrary image/detection pairs to persist.
    assert not hasattr(frame_evidence, 'save_frame_evidence')
    with PrivateEvidenceStore(root, max_bytes=100) as store:
        with pytest.raises(DetectorError, match='detector adapter failed'):
            detect_and_save_frame_evidence(other_image, ImageSpecificAdapter(), .5, store)
        assert list(root.iterdir()) == []
        _, ref = detect_and_save_frame_evidence(image, ImageSpecificAdapter(), .5, store)
        assert store.read(ref) == b'P6\n2 2\n255\n' + image.rgb


def test_frame_evidence_rejects_oversize_before_encoding(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    image = ImageFrame(Frame(2, 2, 0, 0), bytes(12))

    def fail_if_encoded(*args):
        pytest.fail('oversized image must not be encoded')

    monkeypatch.setattr('app.frame_evidence.evidence_ppm', fail_if_encoded)
    with PrivateEvidenceStore(root, max_bytes=12) as store:
        with pytest.raises(ValueError, match='evidence exceeds'):
            detect_and_save_frame_evidence(image, Adapter(), .5, store)
        assert list(root.iterdir()) == []
