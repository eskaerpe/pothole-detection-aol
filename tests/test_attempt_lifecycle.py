import sqlite3

import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance


def setup_store(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.add_report('r')
    store.select('r')
    store.start_batch('b')
    return store


def provenance(attempt):
    return AttemptProvenance('r', 'b', attempt, 'model', 'weights', 'config', 'dataset', 'sampling')


def test_lifecycle_retry_ownership_and_counters(tmp_path):
    store = setup_store(tmp_path)
    store.claim_attempt(provenance('a1'), 'worker')
    assert store.batch_counts('b') == {'queued': 0, 'processing': 1, 'succeeded': 0, 'failed': 0, 'interrupted': 0}
    with pytest.raises(BatchConflict):
        store.publish_attempt('a1', 'other', [])
    store.finish_attempt('a1', 'worker', 'failed', 'decode error')
    assert store.claim('b', 'legacy') is None
    assert store.batch_counts('b')['failed'] == 1
    with pytest.raises(BatchConflict):
        store.claim_attempt(provenance('premature'), 'worker')
    store.retry_attempt('a1')
    with pytest.raises(BatchConflict):
        store.retry_attempt('a1')
    store.claim_attempt(provenance('a2'), 'worker2')
    with pytest.raises(BatchConflict):
        store.publish_attempt('a1', 'worker', [])
    store.publish_attempt('a2', 'worker2', [])
    assert store.batch_counts('b')['succeeded'] == 1
    with store.connect() as conn:
        assert conn.execute('SELECT attempt_id FROM current_results').fetchone() == ('a2',)
        assert conn.execute('SELECT id, status FROM attempts ORDER BY id').fetchall() == [('a1', 'failed'), ('a2', 'succeeded')]
    store.close_batch('b')
    assert store.get_provenance('a2') == provenance('a2')


def test_claim_rolls_back_if_provenance_conflicts_and_close_rejects_open_work(tmp_path):
    store = setup_store(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        store.record_provenance(provenance('a'))
    assert store.batch_counts('b')['queued'] == 1
    with pytest.raises(BatchConflict):
        store.close_batch('b')
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM attempts').fetchone() == (0,)
