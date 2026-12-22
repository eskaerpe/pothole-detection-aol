import subprocess

import pytest

from app.contracts import Detection
from app.storage_quota import StorageRuntime
from app.video_evidence import process_video_evidence
from app.video_processing import VideoLimits


WIDTH, HEIGHT = 16, 16
COLORS = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))
FRAMES = tuple(bytes(color) * (WIDTH * HEIGHT) for color in COLORS)
HEADER = b'P6\n16 16\n255\n'


class Detector:
    simulated = True

    def detect(self, image):
        return [Detection(image.metadata, 'pothole', 0.8, (0, 0, 2, 2))]


@pytest.fixture
def distinct_video(tmp_path):
    path = tmp_path / 'distinct.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'rgb24',
         '-video_size', '16x16', '-framerate', '2', '-i', 'pipe:0',
         '-frames:v', '4', '-c:v', 'libx264rgb', '-crf', '0', '-bf', '2',
         '-threads', '1', str(path)],
        input=b''.join(FRAMES), check=True, timeout=15,
    )
    return path


@pytest.mark.parametrize(('interval', 'indices'), [(.5, [0, 1, 2, 3]), (1, [0, 2])])
def test_saved_pixels_match_sampled_frame_and_pts(distinct_video, tmp_path, interval, indices):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    limits = VideoLimits(100000, 5, 64, 64, 5, 1, 10)
    with StorageRuntime(root, max_storage_bytes=20000, max_entries=20,
                        max_upload_bytes=10000, max_evidence_bytes=3000) as runtime:
        result = process_video_evidence(distinct_video, limits, interval, 4,
                                        Detector(), .5, runtime)
        assert result.coverage.source_frames == 4
        assert result.coverage.samples == len(indices)
        assert result.coverage.coverage_complete()
        assert [(frame.detections[0].frame.index, frame.detections[0].frame.timestamp_ms)
                for frame in result.frames] == [(index, index * 500) for index in indices]
        assert [runtime.evidence.read(frame.reference) for frame in result.frames] == [
            HEADER + FRAMES[index] for index in indices
        ]
