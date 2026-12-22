import subprocess

import pytest

from app.video_processing import VideoError, VideoLimits, sample_video_time
from app.batch_store import BatchStore
from test_p06_pipeline_publication import _setup, _evidence_refs, _bundle_dirs, SyntheticDetector, LIMITS, h264_video
from app.video_evidence import process_attempt_video, VideoEvidenceError


def test_v10_coverage_migration_preserves_unknown_semantics(tmp_path, h264_video):
    store, _, _ = _setup(tmp_path, h264_video)
    path = store.path
    with store.connect() as conn:
        conn.execute('ALTER TABLE attempt_coverage DROP COLUMN source_frames_is_lower_bound')
        conn.execute('PRAGMA user_version = 10')
        conn.execute("INSERT INTO attempt_coverage VALUES ('a1', 4, 2, 0, 1000, 1000, 2, 0, 1, 0)")
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('SELECT source_frames, source_frames_is_lower_bound FROM attempt_coverage').fetchone() == (4, None)


def test_exact_count_is_identified_after_persistence_and_restart(tmp_path, h264_video):
    store, runtime, _ = _setup(tmp_path, h264_video)
    process_attempt_video(store, runtime, 'a1', 'worker-1', LIMITS, 0.5, 100,
                          SyntheticDetector(), 0.5)
    reloaded = BatchStore(store.path)
    reloaded.initialize()
    coverage = reloaded.get_report_results('r1')['attempts'][0]['coverage']
    assert coverage['source_frames_is_lower_bound'] is False


def test_source_limit_rejection_publishes_no_evidence_or_coverage(tmp_path, h264_video):
    store, runtime, _ = _setup(tmp_path, h264_video)
    class Detector(SyntheticDetector):
        def detect(self, image):
            pytest.fail('detector called on over-limit source')

    with pytest.raises(VideoEvidenceError) as error:
        process_attempt_video(store, runtime, 'a1', 'worker-1', LIMITS, 0.5, 2,
                              Detector(), 0.5)
    assert isinstance(error.value.__cause__, VideoError)
    assert error.value.partial_frames == ()
    assert error.value.coverage is None
    reloaded = BatchStore(store.path)
    reloaded.initialize()
    coverage = reloaded.get_report_results('r1')['attempts'][0]['coverage']
    assert coverage is None
    assert _evidence_refs(store) == []
    assert _bundle_dirs(tmp_path / 'private') == []


@pytest.mark.parametrize('frames,cap', [(2, 3), (3, 3), (8, 3)])
def test_b_frames_are_counted_as_decoded_frames(tmp_path, frames, cap):
    path = tmp_path / 'bframes.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    f'testsrc=size=32x24:rate=4:duration={frames / 4}', '-c:v', 'libx264',
                    '-bf', '3', '-g', '30', '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    if frames > cap:
        with pytest.raises(VideoError, match='source frame limit exceeded'):
            sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                              0.5, lambda frame: pytest.fail('unexpected callback'), max_source_frames=cap)
    else:
        report = sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                                   0.5, lambda frame: None, max_source_frames=cap)
        assert report.source_frames == frames
        assert not report.source_frames_is_lower_bound
        assert not report.truncated_by_source_limit


def test_source_limit_rejects_without_prefix(tmp_path):
    path = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    frames = []
    with pytest.raises(VideoError, match='source frame limit exceeded'):
        sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                          0.5, frames.append, max_source_frames=3)
    assert frames == []


def test_source_limit_equal_to_total_is_complete(tmp_path):
    path = tmp_path / 'exact.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=1', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    report = sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                               0.5, lambda frame: None, max_source_frames=4)
    assert not report.truncated_by_source_limit
    assert report.coverage_complete()
