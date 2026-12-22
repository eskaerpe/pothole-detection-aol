import sqlite3

import pytest

from app.batch_store import BatchStore


def test_foundation_records_bind_results_and_reviews_to_matching_attempt(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('r1')
    store.add_report('r2')
    store.select('r1')
    store.select('r2')
    store.start_batch('b')
    with store.connect() as conn:
        conn.execute("INSERT INTO attempts(id,batch_id,report_id,status) VALUES('a','b','r1','queued')")
        conn.execute("INSERT INTO attempts(id,batch_id,report_id,status) VALUES('b2','b','r2','queued')")
        conn.execute("INSERT INTO current_results(report_id,attempt_id) VALUES('r1','a')")
        conn.execute("INSERT INTO reviews(id,report_id,attempt_id,disposition,reviewer,reviewed_at) VALUES('review','r1','a','no_confirmed_finding','admin','2026-01-01T00:00:00Z')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE current_results SET attempt_id='b2' WHERE report_id='r1'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO reviews(id,report_id,attempt_id,disposition,reviewer,reviewed_at) VALUES('bad','r1','b2','confirmed','admin','2026-01-01T00:00:00Z')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO attempts(id,batch_id,report_id,status) VALUES('orphan','missing','r1','queued')")


def test_detection_rejects_invalid_geometry_and_unknown_attempt(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('r')
    store.select('r')
    store.start_batch('b')
    with store.connect() as conn:
        conn.execute("INSERT INTO attempts(id,batch_id,report_id,status) VALUES('a','b','r','processing')")
        sql = 'INSERT INTO detections VALUES (?,?,?,?,?,?,?,?,?,?,?,?)'
        conn.execute(sql, ('d','a',0,0,100,50,'pothole',.5,0,0,100,50))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, ('bad','a',0,0,100,50,'pothole',.5,0,0,101,50))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, ('orphan','unknown',0,0,100,50,'pothole',.5,0,0,100,50))
