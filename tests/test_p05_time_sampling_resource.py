"""Opt-in authorized real-video measurement: P05_TIME_RESOURCE=1 pytest -s this_file.

Linux /proc sampled process-group RSS is an observation, not a memory limit or
an exact peak. The 512 MiB reference applies only to this four-sample test.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIDEO = ROOT / 'data/dataset_1/pothole_video/test/rgb/0081.mp4'
SHA256 = '19697da49b39961dcb36d9485228b1548731ed90e8be780f41998ca775f03ef2'
INTERVAL = float(os.environ.get('P05_TIME_INTERVAL', '1.0'))


def _worker():
    sys.path.insert(0, str(ROOT))
    from app.video_processing import VideoLimits, sample_video_time

    frames = []
    def consume(frame):
        frames.append({'index': frame.metadata.index,
                       'timestamp_ms': frame.metadata.timestamp_ms,
                       'sha256': hashlib.sha256(frame.rgb).hexdigest()})

    start = time.monotonic()
    report = sample_video_time(VIDEO, VideoLimits(1_500_000, 3, 1080, 1080, 4, 1, 60),
                               INTERVAL, consume, max_source_frames=100)
    print(json.dumps({'frames': frames, 'source_frames': report.source_frames,
                      'samples': report.samples, 'missed_bins': report.missed_bins,
                      'last_source_timestamp_ms': report.last_source_timestamp_ms,
                      'last_sample_timestamp_ms': report.last_sample_timestamp_ms,
                      'elapsed_seconds': time.monotonic() - start}))


def _group_rss(group):
    total = 0
    for path in Path('/proc').iterdir():
        if not path.name.isdecimal():
            continue
        try:
            stat = (path / 'stat').read_text()
            fields = stat[stat.rfind(')') + 2:].split()
            if int(fields[2]) == group:
                total += int((path / 'statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')
        except (OSError, ValueError, IndexError):
            continue
    return total


@pytest.mark.skipif(os.environ.get('P05_TIME_RESOURCE') != '1', reason='opt-in local dataset measurement')
def test_authorized_video_time_sampling_resource():
    assert VIDEO.is_file(), f'authorized dataset video missing: {VIDEO}'
    with VIDEO.open('rb') as source:
        assert hashlib.file_digest(source, 'sha256').hexdigest() == SHA256
    probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                            '-show_frames', '-show_entries', 'frame=pts_time', '-of', 'json', str(VIDEO)],
                           check=True, capture_output=True, text=True, timeout=60)
    pts = [float(f['pts_time']) for f in json.loads(probe.stdout)['frames']]
    assert pts and all(b >= a for a, b in zip(pts, pts[1:]))
    expected = []
    target = 0
    for index, timestamp in enumerate(pts):
        if timestamp - pts[0] + 1e-9 >= target * INTERVAL:
            expected.append(index)
            target = int((timestamp - pts[0] + 1e-9) // INTERVAL) + 1
    assert len(expected) <= 4

    worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker'],
                              cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True)
    peak = 0
    deadline = time.monotonic() + 75
    try:
        while worker.poll() is None:
            peak = max(peak, _group_rss(worker.pid))
            if time.monotonic() >= deadline:
                raise TimeoutError('measurement worker exceeded 75 seconds')
            time.sleep(0.01)
        stdout, stderr = worker.communicate(timeout=5)
    finally:
        if worker.poll() is None:
            os.killpg(worker.pid, 9)
            worker.communicate()
    assert worker.returncode == 0, stderr
    result = json.loads(stdout)
    actual = result['frames']
    assert [f['index'] for f in actual] == expected
    assert [f['timestamp_ms'] for f in actual] == pytest.approx([pts[i] * 1000 for i in expected])
    assert result['samples'] == len(expected)
    assert result['source_frames'] == len(pts)
    assert result['missed_bins'] == 0
    assert result['last_source_timestamp_ms'] == pytest.approx(pts[-1] * 1000)
    assert result['last_sample_timestamp_ms'] == pytest.approx(pts[expected[-1]] * 1000)

    # Reference decoding runs separately and is excluded from resource measurement.
    reference = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(VIDEO), '-vsync', '0',
                                  '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    hashes = []
    try:
        frame_size = 1080 * 1080 * 3
        for index in range(len(pts)):
            data = bytearray()
            while len(data) < frame_size:
                chunk = reference.stdout.read(frame_size - len(data))
                assert chunk, f'reference decode ended at frame {index}'
                data.extend(chunk)
            if index in expected:
                hashes.append(hashlib.sha256(data).hexdigest())
        assert not reference.stdout.read(1)
        assert reference.wait(timeout=60) == 0, reference.stderr.read().decode(errors='replace')
    finally:
        if reference.poll() is None:
            reference.kill()
            reference.wait()
        reference.stdout.close()
        reference.stderr.close()
    assert [f['sha256'] for f in actual] == hashes
    assert peak > 0, '/proc RSS sampling unavailable'
    print('\nP05 time sampling measurement: ' + json.dumps({**result, 'peak_group_rss_bytes': peak,
          'rss_poll_interval_seconds': 0.01, 'rss_reference_bytes': 512 * 1024 * 1024}))
    assert peak < 512 * 1024 * 1024, 'observed RSS exceeds test-only reference'


if __name__ == '__main__' and sys.argv[1:] == ['--worker']:
    _worker()
