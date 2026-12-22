import subprocess

import pytest

from app.contracts import Detection
from app.storage_quota import StorageRuntime, QuotaUnavailable
from app.video_processing import VideoLimits
from app.video_evidence import process_video_evidence, VideoEvidenceError


class SyntheticDetector:
    simulated = True

    def detect(self, image):
        return [Detection(image.metadata, 'pothole', 0.8, (0, 0, 2, 2))]


@pytest.fixture
def video(tmp_path):
    path = tmp_path / 'synthetic.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    return path


def test_synthetic_sampling_detector_shared_evidence(video, tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with StorageRuntime(root, max_storage_bytes=20000, max_entries=20,
                        max_upload_bytes=10000, max_evidence_bytes=3000) as runtime:
        result = process_video_evidence(video, VideoLimits(100000, 5, 64, 64, 5, 1, 10),
                                        1, 10, SyntheticDetector(), .5, runtime)
        assert result.coverage.coverage_complete()
        assert result.coverage.source_frames == 4
        assert result.coverage.samples == len(result.frames) == 2
        assert [x.detections[0].frame.index for x in result.frames] == [0, 2]
        assert [x.detections[0].frame.timestamp_ms for x in result.frames] == [0, 1000]
        for frame in result.frames:
            assert runtime.evidence.read(frame.reference).startswith(b'P6\n32 24\n255\n')


def test_quota_failure_exposes_partial_references(video, tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with StorageRuntime(root, max_storage_bytes=4000, max_entries=20,
                        max_upload_bytes=1000, max_evidence_bytes=3000) as runtime:
        with pytest.raises(VideoEvidenceError) as error:
            process_video_evidence(video, VideoLimits(100000, 5, 64, 64, 5, 1, 10),
                                   1, 10, SyntheticDetector(), .5, runtime)
        assert isinstance(error.value.__cause__, QuotaUnavailable)
        assert len(error.value.partial_frames) == 1
        assert runtime.evidence.read(error.value.partial_frames[0].reference).startswith(b'P6')
        assert error.value.coverage is None


def test_incomplete_coverage_is_explicit(video, tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with StorageRuntime(root, max_storage_bytes=20000, max_entries=20,
                        max_upload_bytes=10000, max_evidence_bytes=3000) as runtime:
        result = process_video_evidence(video, VideoLimits(100000, 5, 64, 64, 5, 1, 10),
                                        .1, 10, SyntheticDetector(), .5, runtime)
        assert result.coverage.missed_bins > 0
        assert result.complete is False


def test_detector_failure_preserves_prior_references(video, tmp_path):
    class FailingDetector(SyntheticDetector):
        def detect(self, image):
            if image.metadata.index == 2:
                raise RuntimeError('synthetic failure')
            return super().detect(image)

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with StorageRuntime(root, max_storage_bytes=20000, max_entries=20,
                        max_upload_bytes=10000, max_evidence_bytes=3000) as runtime:
        with pytest.raises(VideoEvidenceError) as error:
            process_video_evidence(video, VideoLimits(100000, 5, 64, 64, 5, 1, 10),
                                   1, 10, FailingDetector(), .5, runtime)
        assert len(error.value.partial_frames) == 1
        assert runtime.evidence.read(error.value.partial_frames[0].reference).startswith(b'P6')
        assert error.value.coverage is None
