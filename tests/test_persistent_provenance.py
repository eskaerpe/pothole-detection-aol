import sqlite3

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance


def test_provenance_persists_for_snapshot_member_and_is_immutable(tmp_path):
    db = tmp_path / 'db.sqlite'
    store = BatchStore(db)
    store.initialize()
    store.add_report('report')
    store.select('report')
    store.start_batch('batch')
    record = AttemptProvenance('report', 'batch', 'attempt', 'model', 'sha256', 'config', 'dataset', 'sample')
    store.claim_attempt(record, 'worker')
    assert BatchStore(db).get_provenance('attempt') == record
    with pytest.raises(sqlite3.IntegrityError):
        store.record_provenance(record)
    with store.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE attempt_provenance SET model_id='other' WHERE attempt_id='attempt'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM attempt_provenance WHERE attempt_id='attempt'")


def test_provenance_rejects_report_outside_snapshot(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('report')
    store.add_report('other')
    store.select('report')
    store.start_batch('batch')
    with pytest.raises(sqlite3.IntegrityError):
        store.record_provenance(AttemptProvenance('other', 'batch', 'attempt', 'model', 'weights', 'config', 'dataset', 'sample'))
    assert store.get_provenance('attempt') is None
