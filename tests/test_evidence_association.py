import sqlite3
import subprocess

from app.video_processing import VideoLimits, decode_video, evidence_ppm

import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection, Frame
from app.private_evidence import PrivateEvidenceStore


def make_store(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('r')
    store.select('r')
    store.start_batch('b')
    store.claim_attempt(AttemptProvenance('r', 'b', 'a', 'model', 'weights', 'config', 'dataset', 'sampling'), 'worker')
    return store


def test_evidence_reference_is_published_atomically_and_survives_reopen(tmp_path):
    store = make_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    ref = 'a' * 64
    store.publish_attempt('a', 'worker', [('d', detection, ref)])
    with BatchStore(store.path).connect() as conn:
        assert conn.execute('SELECT d.id, d.attempt_id, e.evidence_ref FROM detections d JOIN detection_evidence e ON e.detection_id=d.id').fetchall() == [('d', 'a', ref)]
        assert conn.execute('SELECT status FROM attempts WHERE id=?', ('a',)).fetchone() == ('succeeded',)


def test_synthetic_video_evidence_roundtrip_through_publication(tmp_path):
    video = tmp_path / 'synthetic.mp4'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc=size=32x24:rate=4:duration=1', '-c:v', 'libx264',
        '-threads', '1', '-pix_fmt', 'yuv420p', str(video),
    ], check=True)
    frames = decode_video(video, VideoLimits(100000, 2, 32, 24, 4, 1, 10))
    frame = frames[2]
    assert frame.metadata.index == 2
    assert frame.metadata.timestamp_ms == pytest.approx(500)
    detection = Detection(frame.metadata, 'pothole', 0.9, (1, 2, 20, 22))
    expected = evidence_ppm(frame, [detection])
    root = tmp_path / 'evidence'
    root.mkdir(mode=0o700)
    store = make_store(tmp_path)
    with PrivateEvidenceStore(root, max_bytes=len(expected)) as evidence:
        ref = evidence.save(expected)
        store.publish_attempt('a', 'worker', [('d', detection, ref)])
        with BatchStore(store.path).connect() as conn:
            row = conn.execute(
                'SELECT d.frame_index, d.timestamp_ms, e.evidence_ref '
                'FROM detections d JOIN detection_evidence e ON e.detection_id=d.id '
                'WHERE d.id=?', ('d',),
            ).fetchone()
        assert row == (2, 500, ref)
        assert evidence.read(row[2]) == expected
        assert expected.endswith(frame.rgb)


def test_real_private_evidence_reference_roundtrip(tmp_path):
    root = tmp_path / 'evidence'
    root.mkdir(mode=0o700)
    store = make_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    with PrivateEvidenceStore(root, max_bytes=100) as evidence:
        ref = evidence.save(b'private frame')
        store.publish_attempt('a', 'worker', [('d', detection, ref)])
        with store.connect() as conn:
            stored_ref = conn.execute('SELECT evidence_ref FROM detection_evidence WHERE detection_id=?', ('d',)).fetchone()[0]
        assert evidence.read(stored_ref) == b'private frame'


@pytest.mark.parametrize('invalid', [
    'a' * 64 + '\x00suffix', 'a' * 64 + '\x00',
    'a' * 63 + '\x00', 'a' * 32 + '\x00' + 'a' * 31,
    'a' * 63, 'a' * 65,
    'A' * 64, 'g' * 64, 'é' * 32, 'é' * 64, b'a' * 64, None,
])
def test_evidence_constraint_rejects_invalid_references_in_direct_sql(tmp_path, invalid):
    store = make_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    store.publish_attempt('a', 'worker', [('d', detection)])
    with store.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', ('d', invalid))
        conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', ('d', '0123456789abcdef' * 4))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('UPDATE detection_evidence SET evidence_ref=? WHERE detection_id=?', (invalid, 'd'))
        assert conn.execute('SELECT evidence_ref FROM detection_evidence').fetchone() == ('0123456789abcdef' * 4,)


def test_failed_evidence_migration_rolls_back(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    with store.connect() as conn:
        conn.execute('DROP TABLE detection_evidence')
        conn.execute('PRAGMA user_version = 4')

    def fail(conn):
        conn.execute('CREATE TABLE transient_evidence (id TEXT)')
        raise RuntimeError('migration failure')

    monkeypatch.setattr(BatchStore, '_upgrade_evidence', staticmethod(fail))
    with pytest.raises(RuntimeError, match='migration failure'):
        store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (4,)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='transient_evidence'").fetchall() == []


def test_invalid_reference_and_failed_publication_leave_no_associations(tmp_path):
    store = make_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    with pytest.raises(ValueError):
        store.publish_attempt('a', 'worker', [('d', detection, '../bad')])
    with pytest.raises(BatchConflict):
        store.publish_attempt('a', 'wrong', [('d', detection, 'a' * 64)])
    with pytest.raises(sqlite3.IntegrityError):
        store.publish_attempt('a', 'worker', [('d', detection, 'a' * 64), ('d', detection, 'b' * 64)])
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM detections').fetchone() == (0,)
        assert conn.execute('SELECT count(*) FROM detection_evidence').fetchone() == (0,)
        assert conn.execute('SELECT status FROM attempts').fetchone() == ('processing',)


def test_migration_v4_preserves_existing_detection(tmp_path):
    store = make_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    store.publish_attempt('a', 'worker', [('d', detection)])
    with store.connect() as conn:
        conn.execute('DROP TABLE detection_evidence')
        conn.execute('PRAGMA user_version = 4')
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        assert conn.execute('SELECT id, attempt_id FROM detections').fetchall() == [('d', 'a')]
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', ('missing', 'a' * 64))
