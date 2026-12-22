import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance
from test_p07_snapshot_and_integrity import _seed_report


class _BufferedCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows


class _ReaderConnection:
    def __init__(self, conn, trigger, paused, resume, suppress_begin):
        self.conn, self.trigger = conn, trigger
        self.paused, self.resume = paused, resume
        self.suppress_begin, self.triggered = suppress_begin, False

    def __enter__(self):
        self.conn.__enter__()
        return self

    def __exit__(self, *args):
        return self.conn.__exit__(*args)

    def execute(self, sql, *args, **kwargs):
        if self.suppress_begin and sql.strip().upper() == 'BEGIN':
            return None
        cursor = self.conn.execute(sql, *args, **kwargs)
        if not self.triggered and self.trigger in sql:
            self.triggered = True
            rows = cursor.fetchall()
            cursor.close()
            self.paused.set()
            assert self.resume.wait(5), 'writer did not finish'
            return _BufferedCursor(rows)
        return cursor

    def __getattr__(self, name):
        return getattr(self.conn, name)


def _claim(store, report, attempt):
    store.claim_attempt(AttemptProvenance(report, 'batch', attempt, 'm', 'w', 'c', 'd', 'p'), 'worker')


@pytest.mark.parametrize('scenario', ['retry', 'partial_failure', 'history'])
@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'no-begin-control'])
def test_wal_interleaved_scenarios(tmp_path, scenario, suppress_begin):
    path = tmp_path / 'scenario.sqlite'
    writer = BatchStore(path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    if scenario == 'history':
        _seed_report(writer, 'r1')
        writer.select('r1')
        writer.start_batch('batch')
        _claim(writer, 'r1', 'a1')
        writer.fail_attempt_with_evidence('a1', 'worker', 'failed', 'decode failed')
        read = lambda store: store.get_report_results('r1')
        trigger = 'FROM current_results c'
        def write():
            writer.retry_attempt('a1')
            _claim(writer, 'r1', 'a2')
            writer.publish_attempt('a2', 'worker', [])
    else:
        _seed_report(writer, 'r1')
        writer.select('r1')
        if scenario == 'partial_failure':
            _seed_report(writer, 'r2', key='2' * 64)
            writer.select('r2')
        writer.start_batch('batch')
        if scenario == 'partial_failure':
            _claim(writer, 'r2', 'a2')
            writer.publish_attempt('a2', 'worker', [])
        _claim(writer, 'r1', 'a1')
        if scenario == 'retry':
            writer.fail_attempt_with_evidence('a1', 'worker', 'failed', 'decode failed')
            def write():
                writer.retry_attempt('a1')
                _claim(writer, 'r1', 'a2')
        else:
            def write():
                writer.fail_attempt_with_evidence('a1', 'worker', 'failed', 'decode failed')
        read = lambda store: store.get_counters()
        trigger = ('SELECT status FROM attempts WHERE report_id=?' if scenario == 'retry'
                   else 'FROM batch_items i JOIN batches b ON b.id=i.batch_id')
    before = read(writer)
    paused, resume = threading.Event(), threading.Event()
    class Reader(BatchStore):
        def connect(self):
            return _ReaderConnection(super().connect(), trigger, paused, resume, suppress_begin)
    reader = Reader(path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read, reader)
        try:
            assert paused.wait(5), 'reader did not reach the barrier'
            write()
            after = read(writer)
        finally:
            resume.set()
        observed = future.result(timeout=5)
    assert before != after
    if suppress_begin:
        assert observed != before and observed != after
    else:
        assert observed == before


@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'no-begin-control'])
def test_wal_upload_between_counter_queries(tmp_path, suppress_begin):
    path = tmp_path / 'upload.sqlite'
    writer = BatchStore(path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    _seed_report(writer, 'r1')
    before = writer.get_counters()
    paused, resume = threading.Event(), threading.Event()

    class Reader(BatchStore):
        def connect(self):
            return _ReaderConnection(super().connect(), 'SELECT selection, count(*) FROM reports',
                                     paused, resume, suppress_begin)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Reader(path).get_counters)
        try:
            assert paused.wait(5), 'reader did not reach the barrier'
            _seed_report(writer, 'r2', key='2' * 64)
            after = writer.get_counters()
        finally:
            resume.set()
        observed = future.result(timeout=5)
    assert before != after
    if suppress_begin:
        assert observed != before and observed != after
        assert observed['reports'] == before['reports']
        assert observed['processing']['not_started'] == after['processing']['not_started']
    else:
        assert observed == before


@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'no-begin-control'])
def test_wal_filter_membership_change_during_report_list(tmp_path, suppress_begin):
    # Filtering is client-side over selection from the single list query;
    # there is no server-side pagination or filter query to interleave.
    path = tmp_path / 'filter.sqlite'
    writer = BatchStore(path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    _seed_report(writer, 'r1')
    before = writer.list_reports()
    paused, resume = threading.Event(), threading.Event()

    class Reader(BatchStore):
        def connect(self):
            return _ReaderConnection(super().connect(), 'FROM reports r', paused, resume, suppress_begin)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Reader(path).list_reports)
        try:
            assert paused.wait(5), 'reader did not reach the barrier'
            writer.select('r1')
            after = writer.list_reports()
        finally:
            resume.set()
        observed = future.result(timeout=5)
    assert [(r['id'], r['selection']) for r in before] == [('r1', 'pending')]
    assert [(r['id'], r['selection']) for r in after] == [('r1', 'selected')]
    # Both modes return the old filter membership: that field was read by one
    # atomic SQL statement, so suppressing BEGIN is not a negative control here.
    assert observed == before
