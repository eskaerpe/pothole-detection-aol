import json
import subprocess
import sys
import time

import pytest

from app.video_processing import VideoError, VideoLimits, sample_video_time
import app.video_processing as video_processing


def test_coverage_uses_sampled_interval_and_bounded_boundary_tolerance(tmp_path):
    from dataclasses import replace

    path = tmp_path / 'coverage.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-vf', 'setpts=PTS+2/TB',
                    '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    output = []
    report = sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                               1.0, output.append, max_source_frames=10)
    assert output[0].metadata.timestamp_ms == pytest.approx(2000)
    assert report.interval_seconds == 1.0
    assert report.terminal_gap_seconds == pytest.approx(0.75)
    assert report.coverage_complete()
    assert replace(report, terminal_gap_seconds=1.0).coverage_complete()
    assert replace(report, terminal_gap_seconds=1.0 + 5e-10).coverage_complete()
    assert not replace(report, terminal_gap_seconds=1.0 + 2e-9).coverage_complete()
    assert not replace(report, terminal_gap_seconds=1.001).coverage_complete()
    assert not replace(report, missed_bins=1).coverage_complete()
    with pytest.raises(TypeError):
        report.coverage_complete(100.0)


def test_coverage_tolerance_scales_for_small_interval(tmp_path):
    from dataclasses import replace

    path = tmp_path / 'tiny-coverage.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=1:duration=1', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    report = sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 5, 1, 10),
                               1e-6, lambda frame: None, max_source_frames=10)
    assert replace(report, terminal_gap_seconds=1e-6 + 5e-16).coverage_complete()
    assert not replace(report, terminal_gap_seconds=1e-6 + 2e-15).coverage_complete()


def test_subnormal_interval_rejected_before_io(tmp_path):
    with pytest.raises(ValueError, match='interval'):
        sample_video_time(tmp_path / 'missing.mp4', VideoLimits(100, 5, 64, 64, 5, 1, 10),
                          5e-324, lambda frame: None, max_source_frames=10)


def test_tiny_interval_does_not_miss_targets_at_first_frame(tmp_path):
    path = tmp_path / 'single.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=1:duration=1', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    report = sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 5, 1, 10),
                               1e-9, lambda frame: None, max_source_frames=10)
    assert report.samples == 1
    assert report.missed_bins == 0


def test_time_sampling_full_window_with_source_pts_and_pixels(tmp_path):
    path = tmp_path / 'vfr.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=10:duration=1', '-vf',
                    "select='eq(n,0)+eq(n,1)+eq(n,3)+eq(n,6)+eq(n,9)',setpts=PTS+2/TB",
                    '-vsync', 'vfr', '-c:v', 'libx264', '-threads', '1',
                    '-pix_fmt', 'yuv420p', str(path)], check=True)
    probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                            '-show_frames', '-show_entries', 'frame=pts_time', '-of', 'json', str(path)],
                           check=True, capture_output=True, text=True)
    pts = [float(f['pts_time']) for f in json.loads(probe.stdout)['frames']]
    reference = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vsync', '0',
                                '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                               check=True, capture_output=True).stdout
    limits = VideoLimits(2_000_000, 5, 64, 64, 5, 1, 10)
    output = []
    report = sample_video_time(path, limits, 0.25, output.append, max_source_frames=100)
    assert [f.metadata.index for f in output] == [0, 2, 3, 4]
    assert [f.metadata.timestamp_ms for f in output] == pytest.approx([pts[i] * 1000 for i in [0, 2, 3, 4]])
    assert all(f.rgb == reference[f.metadata.index * 2304:(f.metadata.index + 1) * 2304] for f in output)
    assert report.source_frames == 5
    assert report.samples == 4


def test_time_sampling_rejects_cap_without_callbacks(tmp_path):
    path = tmp_path / 'cfr.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    limits = VideoLimits(2_000_000, 5, 64, 64, 2, 1, 10)
    output = []
    with pytest.raises(VideoError, match='sample limit'):
        sample_video_time(path, limits, 0.5, output.append, max_source_frames=100)
    assert not output


def test_gap_deduplication_and_callback_cancellation(tmp_path):
    path = tmp_path / 'gap.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=10:duration=1', '-vf',
                    "select='eq(n,0)+eq(n,9)'", '-vsync', 'vfr', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    limits = VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10)
    output = []
    report = sample_video_time(path, limits, 0.2, output.append, max_source_frames=10)
    assert [frame.metadata.index for frame in output] == [0, 1]
    assert report.missed_bins == 3
    assert report.last_source_timestamp_ms == pytest.approx(900)
    assert report.last_sample_timestamp_ms == pytest.approx(900)
    assert report.terminal_gap_seconds == pytest.approx(0)

    def stop(frame):
        raise RuntimeError('stop')

    with pytest.raises(RuntimeError, match='stop'):
        sample_video_time(path, limits, 0.2, stop, max_source_frames=10)


def test_source_limit_rejects_before_selected_decode_or_callback(tmp_path, monkeypatch):
    path = tmp_path / 'source-limit.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    limits = VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10)
    output = []
    selected_decode = []
    monkeypatch.setattr(video_processing, '_stream_selected', lambda *a, **k: selected_decode.append(True))
    with pytest.raises(VideoError, match='source frame limit exceeded'):
        sample_video_time(path, limits, 1, output.append, max_source_frames=3)
    assert selected_decode == []
    assert output == []


def test_terminal_gap_reports_last_available_frame(tmp_path):
    path = tmp_path / 'terminal.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=4:duration=2', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    limits = VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10)
    report = sample_video_time(path, limits, 1, lambda frame: None, max_source_frames=10)
    assert report.last_source_timestamp_ms == pytest.approx(1750)
    assert report.last_sample_timestamp_ms == pytest.approx(1000)
    assert report.terminal_gap_seconds == pytest.approx(0.75)


def test_malformed_pts_rejected_before_callback(tmp_path, monkeypatch):
    path = tmp_path / 'input.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=1:duration=1', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    original = video_processing._run_bounded

    def malformed(args, *args2, **kwargs):
        if '-vf' in args and 'showinfo' in args[args.index('-vf') + 1]:
            return subprocess.CompletedProcess(args, 0, b'', b'pts_time:not-a-timestamp\n')
        return original(args, *args2, **kwargs)

    monkeypatch.setattr(video_processing, '_run_bounded', malformed)
    output = []
    with pytest.raises(VideoError, match='timestamps'):
        sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 5, 1, 10),
                          1, output.append, max_source_frames=10)
    assert not output


@pytest.mark.parametrize('payload,exit_code', [(b'abc', 0), (b'abcdef', 1)])
def test_partial_decode_or_late_failure(tmp_path, monkeypatch, payload, exit_code):
    original = subprocess.Popen

    def fake_decode(args, **kwargs):
        return original([sys.executable, '-c',
                         f'import os; os.write(1, {payload!r}); raise SystemExit({exit_code})'],
                        **kwargs)

    monkeypatch.setattr(video_processing.subprocess, 'Popen', fake_decode)
    output = []
    with (tmp_path / 'fd').open('wb+') as source:
        with pytest.raises(VideoError, match='decode failed'):
            video_processing._stream_selected(source.fileno(), None, time.monotonic() + 10,
                                             'unused', 1, 1, [0, 1], [0, 1], output.append)
    assert len(output) == (2 if exit_code else 1)


def test_blocking_callback_timeout_is_detected_after_return(tmp_path, monkeypatch):
    from types import SimpleNamespace

    clock = [0.0]
    monkeypatch.setattr(video_processing, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    path = tmp_path / 'callback.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc=size=32x24:rate=1:duration=1', '-c:v', 'libx264',
                    '-threads', '1', '-pix_fmt', 'yuv420p', str(path)], check=True)
    called = []

    def slow(frame):
        called.append(frame)
        clock[0] += 1.0

    with pytest.raises(VideoError, match='timeout'):
        sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 5, 1, 0.8),
                          1, slow, max_source_frames=10)
    assert len(called) == 1


def test_cancellation_after_multiple_callbacks_reaps_decoder_and_closes_pipes(tmp_path, monkeypatch):
    original = subprocess.Popen
    spawned = []

    def controlled_decoder(args, **kwargs):
        process = original([sys.executable, '-c',
                            'import os, time; os.write(1, b"abcdefghi"); time.sleep(30)'],
                           **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(video_processing.subprocess, 'Popen', controlled_decoder)
    delivered = []

    def cancel_on_second(frame):
        delivered.append((frame.metadata.index, frame.rgb))
        if len(delivered) == 2:
            raise RuntimeError('cancel after partial delivery')

    try:
        with (tmp_path / 'fd').open('wb+') as source:
            with pytest.raises(RuntimeError, match='cancel after partial delivery'):
                video_processing._stream_selected(source.fileno(), None, time.monotonic() + 10,
                                                  'unused', 1, 1, [0, 1, 2], [0, 1, 2],
                                                  cancel_on_second)

        assert delivered == [(0, b'abc'), (1, b'def')]
        assert len(spawned) == 1
        assert spawned[0].returncode is not None
        assert spawned[0].poll() == spawned[0].returncode
        assert spawned[0].stdout.closed
        assert spawned[0].stderr.closed
    finally:
        for process in spawned:
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()


@pytest.mark.parametrize(
    'interval,pts,expected,missed,terminal_gap',
    [
        (1.0, [10, 10, 10.4, 13.2, 13.2, 15.1, 15.8], [0, 3, 5], 3, 0.7),
        (1.0, [0, 0.9999999989, 0.9999999991, 1.5], [0, 2], 0, 0.5000000009),
        (0.5, [0, 0.4999999994, 0.4999999996, 0.75], [0, 2], 0, 0.2500000004),
        (2.0, [0, 1.9999999989, 1.9999999991, 2.5], [0, 2], 0, 0.5000000009),
    ],
    ids=['gaps-duplicate-nonzero-start', 'one-second-tolerance',
         'fractional-interval-tolerance', 'capped-tolerance'],
)
def test_irregular_pts_selection_and_early_tolerance(monkeypatch, interval, pts, expected,
                                                     missed, terminal_gap):
    monkeypatch.setattr(video_processing, '_with_snapshot',
                        lambda path, limits, probe, decoder, operation:
                        operation(0, limits, time.monotonic() + 10, probe, decoder))
    monkeypatch.setattr(video_processing, '_probe_snapshot', lambda *args: (1, 1, 20))
    monkeypatch.setattr(video_processing.os, 'lseek', lambda *args: 0)
    payload = ''.join(f'pts_time:{timestamp:.10f}\n' for timestamp in pts).encode('ascii')
    monkeypatch.setattr(video_processing, '_run_bounded',
                        lambda args, *rest, **kwargs: subprocess.CompletedProcess([], 0, b'', payload))
    selected_indices = []
    monkeypatch.setattr(video_processing, '_stream_selected',
                        lambda fd, limits, deadline, decoder, width, height, actual_pts, selected, callback:
                        selected_indices.extend(selected))

    report = sample_video_time('unused', VideoLimits(100, 30, 64, 64, 20, 1, 10),
                               interval, lambda frame: None, max_source_frames=20)
    assert selected_indices == expected
    assert report.source_frames == len(pts)
    assert report.samples == len(expected)
    assert report.missed_bins == missed
    assert report.last_source_timestamp_ms == pytest.approx(pts[-1] * 1000)
    assert report.last_sample_timestamp_ms == pytest.approx(pts[expected[-1]] * 1000)
    assert report.terminal_gap_seconds == pytest.approx(terminal_gap)
