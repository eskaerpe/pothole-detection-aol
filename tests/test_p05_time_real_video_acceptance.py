"""Opt-in correspondence and private-evidence acceptance; no detector inference."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
from decimal import Decimal

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance, Detection
from app.private_evidence import PrivateEvidenceStore
from app.video_processing import VideoLimits, evidence_ppm, sample_video_time


ROOT = Path(__file__).resolve().parents[1]
VIDEO = ROOT / 'data/dataset_1/pothole_video/test/rgb/0081.mp4'
SHA256 = '19697da49b39961dcb36d9485228b1548731ed90e8be780f41998ca775f03ef2'


@pytest.mark.skipif(os.environ.get('P05_REAL_VIDEO') != '1', reason='opt-in local dataset acceptance')
def test_time_samples_correspond_to_source_and_persist_private_evidence(tmp_path):
    assert VIDEO.is_file()
    assert hashlib.sha256(VIDEO.read_bytes()).hexdigest() == SHA256
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
        '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'json', str(VIDEO),
    ], check=True, capture_output=True, text=True)
    pts = [Decimal(frame['best_effort_timestamp_time'])
           for frame in json.loads(probe.stdout)['frames']]
    # Independently select the first source frame reaching each half-second target.
    targets = [pts[0] + Decimal('0.5') * n for n in range(4)]
    expected = [next(i for i, timestamp in enumerate(pts) if timestamp >= target)
                for target in targets if target <= pts[-1]]
    frames = []
    report = sample_video_time(VIDEO, VideoLimits(1_500_000, 3, 1080, 1080, 4, 1, 60),
                               0.5, frames.append, max_source_frames=100)
    assert report.source_frames == len(pts)
    assert report.samples == len(expected) == 4
    assert report.missed_bins == 0
    assert [frame.metadata.index for frame in frames] == expected

    root = tmp_path / 'evidence'
    root.mkdir(mode=0o700)
    db = BatchStore(tmp_path / 'batch.sqlite')
    db.initialize()
    db.add_report('r')
    db.select('r')
    db.start_batch('b')
    db.claim_attempt(AttemptProvenance('r', 'b', 'a', 'fixture', 'fixture', 'fixture',
                                       'fixture', 'time-0.5s'), 'worker')
    refs = []
    with PrivateEvidenceStore(root, max_bytes=4_000_000) as store:
        for frame, index in zip(frames, expected):
            assert (frame.metadata.width, frame.metadata.height) == (1080, 1080)
            assert frame.metadata.timestamp_ms == pytest.approx(float(pts[index] * 1000), abs=0.01)
            pixels = subprocess.run([
                'ffmpeg', '-v', 'error', '-noautorotate', '-i', str(VIDEO),
                '-vf', f'select=eq(n\\,{index})', '-vsync', '0', '-frames:v', '1',
                '-threads', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1',
            ], check=True, capture_output=True).stdout
            assert frame.rgb == pixels
            ref = store.save(evidence_ppm(frame, []))
            assert stat.S_IMODE((root / ref).stat().st_mode) == 0o600
            assert store.read(ref) == b'P6\n1080 1080\n255\n' + pixels
            refs.append(ref)
        # Fabricated detection exercises association only: this is not inference.
        detection = Detection(frames[1].metadata, 'pothole', 0.9, (1, 2, 20, 22))
        db.publish_attempt('a', 'worker', [('d', detection, refs[1])])
    with BatchStore(db.path).connect() as conn:
        row = conn.execute('SELECT d.frame_index, d.timestamp_ms, e.evidence_ref '
                           'FROM detections d JOIN detection_evidence e ON e.detection_id=d.id '
                           'WHERE d.id=?', ('d',)).fetchone()
    assert row[0] == expected[1]
    assert row[1] == pytest.approx(float(pts[expected[1]] * 1000), abs=0.01)
    assert row[2] == refs[1]
    with PrivateEvidenceStore(root, max_bytes=4_000_000) as reopened:
        assert reopened.read(row[2]) == evidence_ppm(frames[1], [])
    assert hashlib.sha256(VIDEO.read_bytes()).hexdigest() == SHA256
