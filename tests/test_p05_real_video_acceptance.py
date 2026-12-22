"""Opt-in local acceptance against the owner's authorized, untracked video."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance, Detection
from app.private_evidence import PrivateEvidenceStore
from app.video_processing import VideoLimits, decode_video, evidence_ppm


VIDEO = Path('data/dataset_1/pothole_video/test/rgb/0081.mp4')
SHA256 = '19697da49b39961dcb36d9485228b1548731ed90e8be780f41998ca775f03ef2'


@pytest.mark.skipif(os.environ.get('P05_REAL_VIDEO') != '1', reason='opt-in local dataset acceptance')
def test_authorized_video_frame_pts_and_private_evidence(tmp_path):
    assert VIDEO.is_file(), f'authorized dataset video missing: {VIDEO}'
    assert hashlib.sha256(VIDEO.read_bytes()).hexdigest() == SHA256
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
        '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'json', str(VIDEO),
    ], check=True, capture_output=True, text=True)
    pts = [float(f['best_effort_timestamp_time']) * 1000
           for f in json.loads(probe.stdout)['frames']]
    frames = decode_video(VIDEO, VideoLimits(1_500_000, 3, 1080, 1080, 4, 12, 60))
    assert [f.metadata.index for f in frames] == [0, 12, 24, 36]
    root = tmp_path / 'evidence'
    root.mkdir(mode=0o700)
    db = BatchStore(tmp_path / 'batch.sqlite')
    db.initialize()
    db.add_report('r')
    db.select('r')
    db.start_batch('b')
    db.claim_attempt(AttemptProvenance('r', 'b', 'a', 'fixture', 'fixture', 'fixture', 'fixture', 'every-12'), 'worker')
    with PrivateEvidenceStore(root, max_bytes=4_000_000) as store:
        refs = []
        for frame in frames:
            index = frame.metadata.index
            assert (frame.metadata.width, frame.metadata.height) == (1080, 1080)
            assert frame.metadata.timestamp_ms == pytest.approx(pts[index], abs=0.01)
            independent = subprocess.run([
                'ffmpeg', '-v', 'error', '-noautorotate', '-i', str(VIDEO),
                '-vf', f'select=eq(n\\,{index})', '-vsync', '0', '-frames:v', '1',
                '-threads', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1',
            ], check=True, capture_output=True).stdout
            assert frame.rgb == independent
            payload = evidence_ppm(frame, [])
            ref = store.save(payload)
            assert stat.S_IMODE((root / ref).stat().st_mode) == 0o600
            assert store.read(ref) == b'P6\n1080 1080\n255\n' + independent
            refs.append(ref)
        # A fabricated box exercises storage associations, not inference.
        detection = Detection(frames[1].metadata, 'pothole', 0.9, (1, 2, 20, 22))
        db.publish_attempt('a', 'worker', [('d', detection, refs[1])])
        with db.connect() as conn:
            row = conn.execute('SELECT d.frame_index, d.timestamp_ms, e.evidence_ref '
                               'FROM detections d JOIN detection_evidence e ON e.detection_id=d.id '
                               'WHERE d.id=?', ('d',)).fetchone()
        assert row[0] == 12
        assert row[1] == pytest.approx(pts[12], abs=0.01)
        assert row[2] == refs[1]
        assert store.read(row[2]) == evidence_ppm(frames[1], [detection])
