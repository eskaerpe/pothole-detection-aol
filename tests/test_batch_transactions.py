import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.batch_store import BatchConflict, BatchStore


def test_snapshot_single_active_batch_and_atomic_claim(tmp_path):
    db = tmp_path / 'test.sqlite'
    store = BatchStore(db)
    store.initialize()
    store.add_report('r1')
    store.add_report('r2')
    store.select('r1')
    store.start_batch('b1')
    store.select('r2')
    with pytest.raises(BatchConflict):
        BatchStore(db).start_batch('b2')
    assert store.members('b1') == ['r1']
    assert store.claim('b1', 'worker1') == 'r1'
    assert BatchStore(db).claim('b1', 'worker2') is None


def test_orphaned_legacy_claim_can_be_released_only_by_owner(tmp_path):
    store = BatchStore(tmp_path / 'test.sqlite')
    store.initialize()
    store.add_report('r1')
    store.select('r1')
    store.start_batch('b1')
    assert store.claim('b1', 'worker1') == 'r1'
    with pytest.raises(BatchConflict):
        store.release_legacy_claim('b1', 'r1', 'other')
    store.release_legacy_claim('b1', 'r1', 'worker1')
    assert store.claim('b1', 'worker2') == 'r1'


def test_failed_start_rolls_back_and_empty_snapshot_is_rejected(tmp_path):
    store = BatchStore(tmp_path / 'test.sqlite')
    store.initialize()
    with pytest.raises(ValueError):
        store.start_batch('empty')
    store.add_report('r1')
    store.select('r1')
    store.start_batch('b1')
    assert store.members('b1') == ['r1']


def test_schema_rejects_duplicate_active_batches_directly(tmp_path):
    db = tmp_path / 'test.sqlite'
    store = BatchStore(db)
    store.initialize()
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO batches(id, active) VALUES ('b1', 1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO batches(id, active) VALUES ('b2', 1)")


def test_simultaneous_batch_starts_have_one_winner(tmp_path):
    db = tmp_path / 'test.sqlite'
    store = BatchStore(db)
    store.initialize()
    store.add_report('r1')
    store.select('r1')
    barrier = Barrier(2)
    def start(batch):
        barrier.wait()
        try:
            BatchStore(db).start_batch(batch)
            return 'started'
        except BatchConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(start, ['b1', 'b2'])) == ['conflict', 'started']
