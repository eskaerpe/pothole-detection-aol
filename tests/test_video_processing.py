import errno
import json
import subprocess
from pathlib import Path

import pytest

from app.contracts import Detection
from app.video_processing import VideoError, VideoLimits, decode_video, evidence_ppm


def limits(**changes):
    values = dict(max_bytes=2_000_000, max_duration_seconds=5, max_width=64,
                  max_height=64, max_frames=4, sample_every=2, timeout_seconds=10)
    values.update(changes)
    return VideoLimits(**values)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / 'fixture.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    return path


def test_actual_video_sampling_and_evidence(video):
    frames = decode_video(video, limits())
    assert [f.metadata.index for f in frames] == [0, 2, 4, 6]
    assert [f.metadata.timestamp_ms for f in frames] == pytest.approx([0, 500, 1000, 1500])
    assert all((f.metadata.width, f.metadata.height, len(f.rgb)) == (32, 24, 2304) for f in frames)
    detection = Detection(frames[1].metadata, 'pothole', 0.9, (1, 2, 20, 22))
    evidence = evidence_ppm(frames[1], [detection])
    assert evidence.startswith(b'P6\n32 24\n255\n')
    assert evidence.endswith(frames[1].rgb)


@pytest.mark.parametrize('offset', [0, 2])
@pytest.mark.parametrize('sample_every,max_frames', [(1, 8), (2, 2)])
def test_variable_rate_and_start_match_frame_pts(tmp_path, offset, sample_every, max_frames):
    path = tmp_path / 'variable.mp4'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc=size=32x24:rate=10:duration=1', '-vf',
        f"select='eq(n,0)+eq(n,1)+eq(n,3)+eq(n,6)+eq(n,9)',setpts=PTS+{offset}/TB",
        '-vsync', 'vfr', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', str(path),
    ], check=True)
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
        '-show_entries', 'frame=pts_time', '-of', 'json', str(path),
    ], check=True, capture_output=True, text=True)
    pts = [float(frame['pts_time']) * 1000 for frame in json.loads(probe.stdout)['frames']]
    assert len(pts) == 5
    assert pts[0] == pytest.approx(offset * 1000)
    assert len({round(pts[i + 1] - pts[i]) for i in range(len(pts) - 1)}) > 1
    # Decode every source frame independently, without sampling or frame duplication.
    reference = subprocess.run([
        'ffmpeg', '-v', 'error', '-i', str(path), '-vsync', '0',
        '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-',
    ], check=True, capture_output=True).stdout
    frame_size = 32 * 24 * 3
    assert len(reference) == len(pts) * frame_size
    source_pixels = [reference[i:i + frame_size] for i in range(0, len(reference), frame_size)]
    assert len(set(source_pixels)) == len(pts)

    frames = decode_video(path, limits(sample_every=sample_every, max_frames=max_frames))
    indexes = list(range(0, len(pts), sample_every))[:max_frames]
    assert [frame.metadata.index for frame in frames] == indexes
    assert [frame.metadata.timestamp_ms for frame in frames] == pytest.approx(
        [pts[i] for i in indexes], abs=0.01)
    for frame, index in zip(frames, indexes):
        assert frame.rgb == source_pixels[index]


def test_evidence_rejects_other_frame(video):
    frames = decode_video(video, limits())
    detection = Detection(frames[0].metadata, 'pothole', 0.9, (1, 2, 20, 22))
    with pytest.raises(ValueError):
        evidence_ppm(frames[1], [detection])


def test_corrupt_and_unsupported_input(tmp_path, video):
    bad = tmp_path / 'bad.mp4'
    bad.write_bytes(b'not a video')
    with pytest.raises(VideoError):
        decode_video(bad, limits())
    unsupported = tmp_path / 'fixture.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-c', 'copy', str(unsupported)], check=True)
    with pytest.raises(VideoError):
        decode_video(unsupported, limits())


@pytest.mark.parametrize('override', [dict(max_bytes=10), dict(max_duration_seconds=1),
                                     dict(max_width=16), dict(max_height=16)])
def test_capacity_limits_reject(video, override):
    with pytest.raises(VideoError):
        decode_video(video, limits(**override))


@pytest.mark.parametrize('kind', ['fifo', 'fifo_symlink', 'directory', 'device'])
def test_nonregular_input_rejected_without_blocking(tmp_path, kind):
    import os
    import sys

    if kind in ('fifo', 'fifo_symlink'):
        fifo = tmp_path / 'input.fifo'
        os.mkfifo(fifo)
        path = fifo
        if kind == 'fifo_symlink':
            path = tmp_path / 'link'
            path.symlink_to(fifo)
    elif kind == 'directory':
        path = tmp_path
    else:
        path = Path('/dev/null')
    code = '''
import sys
from app.video_processing import VideoError, VideoLimits, decode_video
try:
    decode_video(sys.argv[1], VideoLimits(1024, 5, 64, 64, 4, 1, 0.2))
except VideoError as exc:
    assert 'regular file' in str(exc), str(exc)
else:
    raise AssertionError('nonregular input accepted')
'''
    subprocess.run([sys.executable, '-c', code, str(path)], check=True, timeout=5)


def test_snapshot_handles_partial_writes(video, monkeypatch):
    import app.video_processing as processing

    original_write = processing.os.write

    def partial_write(fd, data):
        return original_write(fd, data[:max(1, len(data) // 2)])

    monkeypatch.setattr(processing.os, 'write', partial_write)
    frames = decode_video(video, limits())
    assert [frame.metadata.index for frame in frames] == [0, 2, 4, 6]


def test_snapshot_rejects_zero_progress_write(video, monkeypatch):
    import app.video_processing as processing

    calls = []

    def stalled_write(fd, data):
        calls.append(len(data))
        assert len(calls) == 1, 'snapshot write retried without progress'
        return 0

    monkeypatch.setattr(processing.os, 'write', stalled_write)
    with pytest.raises(VideoError, match='video snapshot write failed'):
        decode_video(video, limits())
    assert len(calls) == 1


@pytest.mark.parametrize('error_code', [errno.ENOSPC, errno.ENOMEM])
def test_snapshot_capacity_error_fails_without_starting_decoder(video, monkeypatch, error_code):
    import os
    import app.video_processing as processing

    descriptors = []
    original_create = processing.os.memfd_create

    def create(*args, **kwargs):
        fd = original_create(*args, **kwargs)
        descriptors.append(fd)
        return fd

    def exhausted(fd, data):
        raise OSError(error_code, 'simulated capacity exhaustion')

    def unexpected_process(*args, **kwargs):
        pytest.fail('decoder must not start after snapshot capacity failure')

    monkeypatch.setattr(processing.os, 'memfd_create', create)
    monkeypatch.setattr(processing.os, 'write', exhausted)
    monkeypatch.setattr(processing.subprocess, 'Popen', unexpected_process)
    with pytest.raises(VideoError, match='video input failed') as exc:
        decode_video(video, limits())
    assert exc.value.__cause__.errno == error_code
    assert len(descriptors) == 1
    with pytest.raises(OSError):
        os.fstat(descriptors[0])


def test_snapshot_times_out_during_repeated_partial_writes(video, monkeypatch):
    import app.video_processing as processing

    original_write = processing.os.write
    writes = []

    def partial_write(fd, data):
        writes.append(len(data))
        assert len(writes) <= 3, 'snapshot write continued after deadline'
        return original_write(fd, data[:1])

    monkeypatch.setattr(processing.os, 'write', partial_write)
    monkeypatch.setattr(processing.time, 'monotonic', lambda: 10 if len(writes) >= 3 else 0)
    with pytest.raises(VideoError, match='video processing timeout'):
        decode_video(video, limits(timeout_seconds=5))
    assert len(writes) == 3
    assert all(size > 1 for size in writes)


def test_regular_file_symlink_is_supported(video, tmp_path):
    link = tmp_path / 'video-link'
    link.symlink_to(video)
    assert len(decode_video(link, limits())) == 4


def test_nonregular_descriptor_rejected_after_path_change(video, tmp_path, monkeypatch):
    import os
    import app.video_processing as processing

    fifo = tmp_path / 'replacement'
    os.mkfifo(fifo)
    original_open = os.open

    def open_replacement(path, flags, *args, **kwargs):
        if Path(path) == video:
            return original_open(fifo, flags, *args, **kwargs)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(processing.os, 'open', open_replacement)
    with pytest.raises(VideoError, match='regular file'):
        decode_video(video, limits())


def test_timeout_is_safe(video):
    with pytest.raises(VideoError, match='timeout'):
        decode_video(video, limits(timeout_seconds=1e-9))


@pytest.mark.parametrize('code,stdout_limit,stderr_limit,reason', [
    ("import time; time.sleep(30)", 64, 64, 'timeout'),
    ("import os,time; os.write(1, b'x'*4096); time.sleep(30)", 64, 64, 'output limit'),
    ("import os,time; os.write(2, b'x'*4096); time.sleep(30)", 64, 64, 'output limit'),
])
def test_bounded_process_is_killed_and_reaped(monkeypatch, code, stdout_limit, stderr_limit, reason):
    import sys
    import time
    import app.video_processing as processing

    original = subprocess.Popen
    children = []

    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(processing.subprocess, 'Popen', spawn)
    with pytest.raises(VideoError, match=reason):
        processing._run_bounded([sys.executable, '-c', code], time.monotonic() + 0.5,
                                stdout_limit, stderr_limit)
    assert len(children) == 1
    assert children[0].returncode is not None
    with pytest.raises(ChildProcessError):
        import os
        os.waitpid(children[0].pid, os.WNOHANG)


def test_decode_uses_bounded_runner_and_restricts_protocols(video, monkeypatch):
    import app.video_processing as processing
    original = processing._run_bounded
    calls = []

    def capture(args, deadline, stdout_limit, stderr_limit, **kwargs):
        calls.append((args, stdout_limit, stderr_limit))
        return original(args, deadline, stdout_limit, stderr_limit, **kwargs)

    monkeypatch.setattr(processing, '_run_bounded', capture)
    decode_video(video, limits())
    assert len(calls) == 2
    assert all('-protocol_whitelist' in args and args[args.index('-protocol_whitelist') + 1] == 'fd'
               and args[args.index('-enable_drefs') + 1] == '0'
               for args, _, _ in calls)
    assert calls[1][1] == 32 * 24 * 3 * limits().max_frames
    assert all(0 < stderr_limit <= 1_000_000 for _, _, stderr_limit in calls)


def test_bounded_process_accepts_exact_limits():
    import sys
    import time
    from app.video_processing import _run_bounded

    result = _run_bounded([sys.executable, '-c', "import os; os.write(1,b'abc'); os.write(2,b'de')"],
                          time.monotonic() + 5, 3, 2)
    assert result.stdout == b'abc'
    assert result.stderr == b'de'


def test_frame_cap_stops_sampling(video):
    frames = decode_video(video, limits(max_frames=2, sample_every=1))
    assert [frame.metadata.index for frame in frames] == [0, 1]
    assert [frame.metadata.timestamp_ms for frame in frames] == pytest.approx([0, 250])


def test_limits_must_be_explicit_and_positive():
    with pytest.raises(ValueError):
        limits(max_frames=0)
    with pytest.raises(ValueError):
        limits(timeout_seconds=float('nan'))


def test_rejects_quicktime_even_with_mp4_extension(tmp_path, video):
    disguised = tmp_path / 'disguised.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-c', 'copy', '-f', 'mov', str(disguised)], check=True)
    with pytest.raises(VideoError):
        decode_video(disguised, limits())


def test_path_replacement_after_probe_does_not_change_decode(video, tmp_path, monkeypatch):
    import app.video_processing as processing
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(b'not a video')
    original = processing._run_bounded
    calls = []
    def replace_after_probe(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            replacement.replace(video)
        return result
    monkeypatch.setattr(processing, '_run_bounded', replace_after_probe)
    assert len(decode_video(video, limits())) == 4


def test_cross_attempt_evidence_rejected(video):
    first = decode_video(video, limits())[0]
    second = decode_video(video, limits())[0]
    detection = Detection(first.metadata, 'pothole', 0.9, (1, 2, 20, 22))
    with pytest.raises(ValueError):
        evidence_ppm(second, [detection])
