import sqlite3

import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection, Frame


def setup_store(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('r')
    store.select('r')
    store.start_batch('b')
    record = AttemptProvenance('r', 'b', 'a', 'model', 'weights', 'config', 'dataset', 'sampling')
    store.claim_attempt(record, 'worker')
    return store


def test_publish_detections_and_success_atomically(tmp_path):
    store = setup_store(tmp_path)
    detection = Detection(Frame(100, 80, 1, 100), 'pothole', 0.9, (1, 2, 5, 6))
    with pytest.raises(BatchConflict):
        store.publish_attempt('a', 'wrong', [('d', detection)])
    with pytest.raises(sqlite3.IntegrityError):
        store.publish_attempt('a', 'worker', [('d', detection), ('d', detection)])
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM detections').fetchone() == (0,)
        assert conn.execute('SELECT status FROM attempts').fetchone() == ('processing',)
        assert conn.execute('SELECT count(*) FROM current_results').fetchone() == (0,)
    store.publish_attempt('a', 'worker', [('d', detection)])
    with store.connect() as conn:
        assert conn.execute('SELECT id, attempt_id FROM detections').fetchall() == [('d', 'a')]
        assert conn.execute('SELECT status FROM attempts').fetchone() == ('succeeded',)
        assert conn.execute('SELECT attempt_id FROM current_results').fetchone() == ('a',)
    with pytest.raises(BatchConflict):
        store.publish_attempt('a', 'worker', [])


def test_no_orphan_or_mismatched_provenance(tmp_path):
    store = setup_store(tmp_path)
    with store.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO attempt_provenance VALUES ('missing','r','b','m','w','c','d','s')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE attempts SET id='other' WHERE id='a'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM attempts WHERE id='a'")


def test_success_requires_explicit_publication(tmp_path):
    store = setup_store(tmp_path)
    with pytest.raises(ValueError):
        store.finish_attempt('a', 'worker', 'succeeded')
