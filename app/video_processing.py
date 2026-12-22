"""Bounded, in-memory video sampling; callers own private evidence publication."""

from dataclasses import dataclass
import fcntl
import json
import math
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import time

from app.contracts import Detection, Frame
from app.detector import ImageFrame


class VideoError(ValueError):
    pass


@dataclass(frozen=True)
class VideoLimits:
    max_bytes: int
    max_duration_seconds: float
    max_width: int
    max_height: int
    max_frames: int
    sample_every: int
    timeout_seconds: float

    def __post_init__(self):
        for value in (self.max_bytes, self.max_width, self.max_height, self.max_frames, self.sample_every):
            if type(value) is not int or value <= 0:
                raise ValueError('positive integer limits required')
        for value in (self.max_duration_seconds, self.timeout_seconds):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError('positive finite limits required')


@dataclass(frozen=True)
class TimeSamplingReport:
    source_frames: int
    samples: int
    missed_bins: int
    last_source_timestamp_ms: float
    last_sample_timestamp_ms: float
    format_duration_seconds: float
    terminal_gap_seconds: float
    interval_seconds: float
    truncated_by_source_limit: bool = False

    @property
    def source_frames_is_lower_bound(self):
        return self.truncated_by_source_limit

    def coverage_complete(self):
        """Check against the sampled interval using the sampler's tolerance."""
        tolerance = min(1e-9, self.interval_seconds * 1e-9)
        return (not self.truncated_by_source_limit and self.missed_bins == 0
                and self.terminal_gap_seconds <= self.interval_seconds + tolerance)


def _run_bounded(args, deadline, stdout_limit, stderr_limit, *, input_fd=None, should_cancel=None):
    if callable(should_cancel) and should_cancel():
        raise VideoError('video processing cancelled')
    if deadline <= time.monotonic():
        raise VideoError('video processing timeout')
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, pass_fds=(() if input_fd is None else (input_fd,)))
    except OSError as exc:
        raise VideoError('video probe or decode failed') from exc
    buffers = {process.stdout: bytearray(), process.stderr: bytearray()}
    limits = {process.stdout: stdout_limit, process.stderr: stderr_limit}
    try:
        with selectors.DefaultSelector() as selector:
            for stream in buffers:
                selector.register(stream, selectors.EVENT_READ)
            while selector.get_map():
                if callable(should_cancel) and should_cancel():
                    raise VideoError('video processing cancelled')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VideoError('video processing timeout')
                wait = min(remaining, 0.1) if callable(should_cancel) else remaining
                for key, _ in selector.select(wait):
                    stream = key.fileobj
                    chunk = os.read(stream.fileno(), min(65536, limits[stream] - len(buffers[stream]) + 1))
                    if not chunk:
                        selector.unregister(stream)
                    elif len(buffers[stream]) + len(chunk) > limits[stream]:
                        raise VideoError('video output limit exceeded')
                    else:
                        buffers[stream].extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VideoError('video processing timeout')
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise VideoError('video processing timeout') from exc
        if returncode:
            raise VideoError('video probe or decode failed')
        return subprocess.CompletedProcess(args, returncode, bytes(buffers[process.stdout]),
                                           bytes(buffers[process.stderr]))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()


def decode_video(path, limits, *, ffprobe='ffprobe', ffmpeg='ffmpeg'):
    return _with_snapshot(path, limits, ffprobe, ffmpeg, _decode_snapshot)


def _with_snapshot(path, limits, ffprobe, ffmpeg, operation):
    """Sample source presentation timestamps; deadline excludes stalled filesystem I/O."""
    if not isinstance(limits, VideoLimits):
        raise ValueError('explicit VideoLimits required')
    deadline = time.monotonic() + limits.timeout_seconds

    # A sealed snapshot is seekable and cannot change between probe and decode.
    try:
        fd = os.memfd_create("video-input", os.MFD_ALLOW_SEALING)
        owns_source = type(path) is not int
        if owns_source:
            read_fd = os.open(Path(path), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        else:
            if path < 0:
                raise ValueError('valid source file descriptor required')
            read_fd = path
            os.lseek(read_fd, 0, os.SEEK_SET)
        try:
            if not stat.S_ISREG(os.fstat(read_fd).st_mode):
                raise VideoError("video input must be a regular file")
            remaining = limits.max_bytes + 1
            while remaining:
                if time.monotonic() >= deadline:
                    raise VideoError("video processing timeout")
                chunk = os.read(read_fd, min(remaining, 65536))
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    if time.monotonic() >= deadline:
                        raise VideoError("video processing timeout")
                    written = os.write(fd, view)
                    if written <= 0:
                        raise VideoError("video snapshot write failed")
                    view = view[written:]
                remaining -= len(chunk)
        finally:
            if owns_source:
                os.close(read_fd)
        if os.lseek(fd, 0, os.SEEK_END) > limits.max_bytes:
            raise VideoError("video missing or byte limit exceeded")
        os.lseek(fd, 0, os.SEEK_SET)
        header = os.read(fd, 12)
        if len(header) != 12 or header[4:8] != b"ftyp" or header[8:12] not in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V "):
            raise VideoError("unsupported MP4 brand")
        # Linux fcntl seal constants are absent from some Python builds.
        fcntl.fcntl(fd, 1033, 0x0001 | 0x0002 | 0x0004 | 0x0008)
        os.lseek(fd, 0, os.SEEK_SET)
        return operation(fd, limits, deadline, ffprobe, ffmpeg)
    except OSError as exc:
        raise VideoError("video input failed") from exc
    finally:
        if "fd" in locals():
            os.close(fd)


def _probe_snapshot(fd, limits, deadline, ffprobe):
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        probe = _run_bounded([ffprobe, '-v', 'error', '-protocol_whitelist', 'fd', '-f', 'mov', '-enable_drefs', '0', '-show_entries',
                     'format=format_name,duration:stream=codec_type,codec_name,width,height',
                     '-of', 'json', '-fd', str(fd), 'fd:'], deadline, 1_000_000, 1_000_000, input_fd=fd)
        info = json.loads(probe.stdout)
        fmt = info['format']
        duration = float(fmt['duration'])
        videos = [stream for stream in info['streams'] if stream.get('codec_type') == 'video']
        if ('mp4' not in fmt['format_name'].split(',') or len(videos) != 1
                or not math.isfinite(duration) or not 0 < duration <= limits.max_duration_seconds):
            raise VideoError('unsupported format or duration')
        stream = videos[0]
        width, height = stream['width'], stream['height']
        if (stream.get('codec_name') != 'h264' or type(width) is not int or type(height) is not int
                or not 0 < width <= limits.max_width or not 0 < height <= limits.max_height):
            raise VideoError('unsupported codec or dimensions')
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        if isinstance(exc, VideoError):
            raise
        raise VideoError('invalid video metadata') from exc

    return width, height, duration


def sample_video_time(path, limits, interval_seconds, callback, *, max_source_frames,
                      ffprobe='ffprobe', ffmpeg='ffmpeg'):
    """Select the first source frame at or after each elapsed-time target.

    The interval must be at least 1 nanosecond. Target comparisons allow an
    early tolerance of at most 1 nanosecond and one billionth of the interval.
    Timestamp-to-interval ratios that overflow are rejected as invalid video.
    Targets start at the first PTS and end at the last available source PTS.
    A frame crossing multiple targets is delivered once; skipped targets are
    counted. The report exposes the last-frame to last-sample gap: no fixed
    terminal tolerance is enforced. Format duration is container-reported and
    is not necessarily the presentation window, especially for nonzero starts.
    Callbacks can have partial effects if decoding subsequently fails. The
    deadline cannot interrupt a blocking callback or stalled filesystem I/O;
    callback exceptions propagate after process cleanup.

    The timestamp pass emits at most max_source_frames + 1 decoded frames;
    the extra frame detects an over-limit source, which is rejected before
    selected-frame decoding or callbacks. Codec reordering, demuxing and the
    input snapshot can read beyond that prefix. Callers own
    memory retained by callbacks.
    """
    return _sample_video_time(path, None, limits, interval_seconds, callback,
                              max_source_frames=max_source_frames, ffprobe=ffprobe, ffmpeg=ffmpeg)


def sample_video_time_fd(source_fd, limits, interval_seconds, callback, *, max_source_frames,
                         ffprobe='ffprobe', ffmpeg='ffmpeg', should_cancel=None):
    """Sample time targets from an already-opened verified regular file descriptor."""
    if type(source_fd) is not int or source_fd < 0:
        raise ValueError('valid source file descriptor required')
    return _sample_video_time(source_fd, None, limits, interval_seconds, callback,
                              max_source_frames=max_source_frames, ffprobe=ffprobe,
                              ffmpeg=ffmpeg, should_cancel=should_cancel)


def _sample_video_time(path, source_fd, limits, interval_seconds, callback, *, max_source_frames,
                       ffprobe='ffprobe', ffmpeg='ffmpeg', should_cancel=None):
    if (type(interval_seconds) not in (int, float) or not math.isfinite(interval_seconds)
            or interval_seconds < 1e-9 or type(max_source_frames) is not int
            or max_source_frames <= 0 or not callable(callback)):
        raise ValueError('valid interval, callback and source frame limit required')

    def run(fd, limits, deadline, ffprobe, ffmpeg):
        width, height, duration = _probe_snapshot(fd, limits, deadline, ffprobe)
        os.lseek(fd, 0, os.SEEK_SET)
        probe_kwargs = {'input_fd': fd}
        if should_cancel is not None:
            probe_kwargs['should_cancel'] = should_cancel
        result = _run_bounded([ffmpeg, '-hide_banner', '-v', 'info', '-xerror', '-noautorotate', '-copyts',
                               '-protocol_whitelist', 'fd', '-f', 'mov', '-enable_drefs', '0',
                               '-fd', str(fd), '-i', 'fd:', '-map', '0:v:0', '-an', '-sn', '-dn',
                               '-vf', f'trim=end_frame={max_source_frames + 1},showinfo',
                               '-vsync', '0', '-frames:v', str(max_source_frames + 1),
                               '-threads', '1', '-f', 'null', '-'], deadline,
                              1024, max(1_000_000, (max_source_frames + 1) * 1024), **probe_kwargs)
        try:
            pts = [float(value) for value in re.findall(rb'\bpts_time:([^\s]+)', result.stderr)]
        except ValueError as exc:
            raise VideoError('invalid frame timestamps') from exc
        if (not pts or len(pts) > max_source_frames + 1
                or any(not math.isfinite(p) or p < 0 for p in pts)
                or any(b < a for a, b in zip(pts, pts[1:]))):
            raise VideoError('invalid frame timestamps')
        source_frames = len(pts)
        if source_frames > max_source_frames:
            raise VideoError('source frame limit exceeded')
        truncated = False
        selected = []
        target = 0
        missed = 0
        tolerance = min(1e-9, interval_seconds * 1e-9)
        for index, timestamp in enumerate(pts):
            elapsed = timestamp - pts[0]
            ratio = (elapsed + tolerance) / interval_seconds
            if not math.isfinite(ratio):
                raise VideoError('timestamp interval ratio too large')
            reached = math.floor(ratio)
            if reached >= target:
                selected.append(index)
                next_target = reached + 1
                missed += max(0, next_target - target - 1)
                target = next_target
                if len(selected) > limits.max_frames:
                    raise VideoError('sample limit exceeded')
        os.lseek(fd, 0, os.SEEK_SET)
        if should_cancel is not None:
            _stream_selected(fd, limits, deadline, ffmpeg, width, height, pts, selected, callback,
                             should_cancel=should_cancel)
        else:
            _stream_selected(fd, limits, deadline, ffmpeg, width, height, pts, selected, callback)
        tail_gap = pts[-1] - pts[selected[-1]]
        return TimeSamplingReport(source_frames, len(selected), missed, pts[-1] * 1000,
                                  pts[selected[-1]] * 1000, duration,
                                  tail_gap, interval_seconds, truncated)

    return _with_snapshot(path, limits, ffprobe, ffmpeg, run)


def _stream_selected(fd, limits, deadline, ffmpeg, width, height, pts, selected, callback, *, should_cancel=None):
    if callable(should_cancel) and should_cancel():
        raise VideoError('video processing cancelled')
    args = [ffmpeg, '-hide_banner', '-v', 'error', '-xerror', '-noautorotate', '-copyts',
            '-protocol_whitelist', 'fd', '-f', 'mov', '-enable_drefs', '0', '-fd', str(fd),
            '-i', 'fd:', '-map', '0:v:0', '-an', '-sn', '-dn', '-vsync', '0',
            '-threads', '1', '-frames:v', str(len(pts)), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1']
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, pass_fds=(fd,))
    except OSError as exc:
        raise VideoError('video probe or decode failed') from exc
    frame_size = width * height * 3
    buffer = bytearray()
    stderr_size = 0
    index = 0
    wanted = iter(selected)
    next_index = next(wanted, None)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            selector.register(process.stderr, selectors.EVENT_READ)
            while selector.get_map():
                if callable(should_cancel) and should_cancel():
                    raise VideoError('video processing cancelled')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VideoError('video processing timeout')
                wait = min(remaining, 0.1) if callable(should_cancel) else remaining
                for key, _ in selector.select(wait):
                    stream = key.fileobj
                    chunk = os.read(stream.fileno(), min(65536, frame_size - len(buffer))
                                    if stream is process.stdout else 65536)
                    if not chunk:
                        selector.unregister(stream)
                    elif stream is process.stderr:
                        stderr_size += len(chunk)
                        if stderr_size > 1_000_000:
                            raise VideoError('video output limit exceeded')
                    else:
                        buffer.extend(chunk)
                        if len(buffer) == frame_size:
                            if index >= len(pts):
                                raise VideoError('decoded frame count mismatch')
                            if index == next_index:
                                callback(ImageFrame(Frame(width, height, index, pts[index] * 1000), bytes(buffer)))
                                next_index = next(wanted, None)
                            buffer.clear()
                            index += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VideoError('video processing timeout')
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise VideoError('video processing timeout') from exc
        if returncode or buffer or index != len(pts) or next_index is not None:
            raise VideoError('video decode failed or frame count mismatch')
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()


def _decode_snapshot(fd, limits, deadline, ffprobe, ffmpeg):
    width, height, _ = _probe_snapshot(fd, limits, deadline, ffprobe)
    os.lseek(fd, 0, os.SEEK_SET)
    result = _run_bounded([ffmpeg, '-hide_banner', '-v', 'info', '-xerror', '-noautorotate', '-copyts',
                  '-protocol_whitelist', 'fd', '-f', 'mov', '-enable_drefs', '0', '-fd', str(fd), '-i', 'fd:', '-map', '0:v:0', '-an', '-sn', '-dn',
                  '-vf', f'select=not(mod(n\\,{limits.sample_every})),trim=end_frame={limits.max_frames},showinfo',
                  '-vsync', '0', '-frames:v', str(limits.max_frames), '-threads', '1',
                  '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'], deadline,
                  width * height * 3 * limits.max_frames, 1_000_000, input_fd=fd)
    timestamps = re.findall(rb'\bpts_time:([^\s]+)', result.stderr)
    frame_bytes = width * height * 3
    if not result.stdout or len(result.stdout) % frame_bytes:
        raise VideoError('empty or partial decoded frame')
    count = len(result.stdout) // frame_bytes
    if count > limits.max_frames or len(timestamps) != count:
        raise VideoError('frame and timestamp count mismatch')
    frames = []
    previous = -1.0
    for i, raw_time in enumerate(timestamps):
        try:
            timestamp = float(raw_time) * 1000
        except ValueError as exc:
            raise VideoError('invalid frame timestamp') from exc
        if not math.isfinite(timestamp) or timestamp < 0 or timestamp < previous:
            raise VideoError('invalid frame timestamp order')
        previous = timestamp
        meta = Frame(width, height, i * limits.sample_every, timestamp)
        frames.append(ImageFrame(meta, result.stdout[i * frame_bytes:(i + 1) * frame_bytes]))
    return tuple(frames)


def max_ppm_evidence_bytes(width: int, height: int) -> int:
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise ValueError('positive integer dimensions required')
    return len(f'P6\n{width} {height}\n255\n'.encode('ascii')) + width * height * 3


def evidence_ppm(image, detections):
    if not isinstance(image, ImageFrame):
        raise ValueError('ImageFrame required')
    for detection in detections:
        if not isinstance(detection, Detection) or detection.frame is not image.metadata:
            raise ValueError('detection does not match evidence frame')
    return f'P6\n{image.metadata.width} {image.metadata.height}\n255\n'.encode('ascii') + image.rgb
