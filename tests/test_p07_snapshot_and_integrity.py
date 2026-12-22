import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection, Frame


def _seed_report(store, report_id, *, key='a' * 64):
    store.add_report(
        report_id,
        road_location='Jalan Merdeka',
        observed_date='2026-11-30',
        received_at='2026-11-30T00:00:00Z',
        video_storage_key=key,
        size_bytes=1200,
        created_at='2026-11-30T00:00:00Z',
    )
    with store.connect() as conn:
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def _seed_succeeded_report(store, report_id, batch_id, attempt_id, boxes=((1, 1, 10, 10),)):
    _seed_report(store, report_id)
    store.select(report_id)
    store.start_batch(batch_id)
    prov = AttemptProvenance(report_id, batch_id, attempt_id, 'm1', 'w1', 'c1', 'd1', 'time-2.0s')
    store.claim_attempt(prov, 'worker-1')
    frame = Frame(32, 24, 0, 0.0)
    entries = [
        (f'{attempt_id}:0:{idx}', Detection(frame, 'pothole', 0.9, box), 'b' * 64)
        for idx, box in enumerate(boxes)
    ]
    store.publish_attempt(attempt_id, 'worker-1', entries)
    store.close_batch(batch_id)
    return [entry[0] for entry in entries]


class _PausedConnectionProxy:
    def __init__(self, conn, trigger_sql, paused_event, resume_event, state):
        self._conn = conn
        self._trigger_sql = trigger_sql
        self._paused_event = paused_event
        self._resume_event = resume_event
        self._state = state

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._conn.__exit__(exc_type, exc_val, exc_tb)

    def execute(self, sql, *args, **kwargs):
        result = self._conn.execute(sql, *args, **kwargs)
        if not self._state['triggered'] and self._trigger_sql in sql:
            self._state['triggered'] = True
            self._paused_event.set()
            assert self._resume_event.wait(timeout=5.0), 'timed out waiting for concurrent writer'
        return result

    def __getattr__(self, name):
        return getattr(self._conn, name)


class _InterleavedBatchStore(BatchStore):
    def __init__(self, path, trigger_sql, paused_event, resume_event):
        super().__init__(path)
        self._trigger_sql = trigger_sql
        self._paused_event = paused_event
        self._resume_event = resume_event
        self._state = {'triggered': False}

    def connect(self):
        return _PausedConnectionProxy(
            super().connect(),
            self._trigger_sql,
            self._paused_event,
            self._resume_event,
            self._state,
        )


def test_submit_review_requires_explicit_expected_review_id_and_rejects_stale_tokens(tmp_path):
    from app.batch_store import NO_REVIEW_TOKEN as STORE_NO_REVIEW
    from app.contracts import NO_REVIEW_TOKEN

    assert NO_REVIEW_TOKEN == '__no_review__'
    assert STORE_NO_REVIEW == NO_REVIEW_TOKEN

    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    det_ids = _seed_succeeded_report(store, 'r1', 'b1', 'a1', boxes=((1, 1, 8, 8), (10, 10, 20, 20)))

    before = store.get_report_results('r1')
    assert before['current_review'] is None
    assert before['expected_review_id'] == NO_REVIEW_TOKEN

    with pytest.raises(ValueError, match='expected_review_id'):
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin')
    for bad_token in (None, '', '   ', '\t'):
        with pytest.raises(ValueError, match='expected_review_id'):
            store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', expected_review_id=bad_token)

    rev1 = store.submit_review(
        'r1', 'a1', 'confirmed',
        reviewer='admin',
        detection_judgments={det_ids[0]: 'confirmed', det_ids[1]: 'false_positive'},
        expected_review_id=NO_REVIEW_TOKEN,
        now=1000.0,
    )
    assert store.get_report_results('r1')['expected_review_id'] == rev1['review_id']

    # Stale submission 1: reusing NO_REVIEW_TOKEN after rev1 must raise BatchConflict.
    with pytest.raises(BatchConflict, match='review'):
        store.submit_review(
            'r1', 'a1', 'needs_further_inspection',
            reviewer='admin',
            expected_review_id=NO_REVIEW_TOKEN,
            now=1001.0,
        )

    rev2 = store.submit_review(
        'r1', 'a1', 'needs_further_inspection',
        reviewer='admin',
        expected_review_id=rev1['review_id'],
        now=1002.0,
    )

    # Stale submission 2: reusing rev1 after rev2 must raise BatchConflict without changing history.
    with pytest.raises(BatchConflict, match='review'):
        store.submit_review(
            'r1', 'a1', 'confirmed',
            reviewer='admin',
            expected_review_id=rev1['review_id'],
            now=1003.0,
        )

    after = store.get_report_results('r1')
    assert len(after['review_history']) == 2
    assert after['current_review']['review_id'] == rev2['review_id']


def test_no_confirmed_finding_rejects_confirmed_judgments_and_allows_others(tmp_path):
    from app.contracts import NO_REVIEW_TOKEN

    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    det_ids = _seed_succeeded_report(store, 'r1', 'b1', 'a1', boxes=((1, 1, 8, 8),))

    with pytest.raises(ValueError, match='no_confirmed_finding'):
        store.submit_review(
            'r1', 'a1', 'no_confirmed_finding',
            reviewer='admin',
            detection_judgments={det_ids[0]: 'confirmed'},
            expected_review_id=NO_REVIEW_TOKEN,
        )
    res = store.get_report_results('r1')
    assert res['review_history'] == []

    rev1 = store.submit_review(
        'r1', 'a1', 'no_confirmed_finding',
        reviewer='admin',
        detection_judgments={det_ids[0]: 'false_positive'},
        expected_review_id=NO_REVIEW_TOKEN,
        now=1000.0,
    )
    assert rev1['disposition'] == 'no_confirmed_finding'

    rev2 = store.submit_review(
        'r1', 'a1', 'no_confirmed_finding',
        reviewer='admin',
        detection_judgments=None,
        expected_review_id=rev1['review_id'],
        now=1001.0,
    )
    assert rev2['detection_judgments'] == {}


def test_fresh_schema_is_v9_and_enforces_judgment_persistence_boundaries(tmp_path):
    from app.contracts import NO_REVIEW_TOKEN

    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {'reviews_id_attempt_idx', 'detections_id_attempt_idx'}.issubset(indexes)

    dets1 = _seed_succeeded_report(store, 'r1', 'b1', 'a1', boxes=((1, 1, 8, 8), (10, 10, 20, 20)))
    dets2 = _seed_succeeded_report(store, 'r2', 'b2', 'a2', boxes=((2, 2, 9, 9),))

    rev1 = store.submit_review(
        'r1', 'a1', 'confirmed',
        reviewer='admin',
        detection_judgments={dets1[0]: 'confirmed'},
        expected_review_id=NO_REVIEW_TOKEN,
        now=1000.0,
    )

    # Post-commit judgment INSERT into an existing review fails with PRAGMA foreign_keys ON and OFF.
    for fk_mode in ('ON', 'OFF'):
        with sqlite3.connect(store.path) as conn:
            conn.execute(f'PRAGMA foreign_keys = {fk_mode}')
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    'INSERT INTO review_detection_judgments(review_id, attempt_id, detection_id, judgment) VALUES (?, ?, ?, ?)',
                    (rev1['review_id'], 'a1', dets1[1], 'false_positive'),
                )

    # Cross-attempt judgment INSERT fails in submit_review and at SQLite boundary (with FK ON and OFF).
    with pytest.raises(ValueError, match='detection'):
        store.submit_review(
            'r1', 'a1', 'confirmed',
            reviewer='admin',
            detection_judgments={dets2[0]: 'confirmed'},
            expected_review_id=rev1['review_id'],
        )
    for fk_mode in ('ON', 'OFF'):
        with sqlite3.connect(store.path) as conn:
            conn.execute(f'PRAGMA foreign_keys = {fk_mode}')
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    'INSERT INTO review_detection_judgments(review_id, attempt_id, detection_id, judgment) VALUES (?, ?, ?, ?)',
                    ('uncommitted-rev-' + fk_mode, 'a1', dets2[0], 'confirmed'),
                )

    # Direct SQLite insert of no_confirmed_finding review with a pre-inserted confirmed judgment fails via trigger.
    with sqlite3.connect(store.path) as conn:
        conn.execute('PRAGMA foreign_keys = ON')
        with pytest.raises(sqlite3.IntegrityError, match='no_confirmed_finding'):
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                'INSERT INTO review_detection_judgments(review_id, attempt_id, detection_id, judgment) VALUES (?, ?, ?, ?)',
                ('rev-bad-combo', 'a1', dets1[0], 'confirmed'),
            )
            conn.execute(
                "INSERT INTO reviews(id, report_id, attempt_id, disposition, reviewer, reviewed_at, note) "
                "VALUES ('rev-bad-combo', 'r1', 'a1', 'no_confirmed_finding', 'admin', '2026-11-30T00:00:00Z', NULL)"
            )
        conn.rollback()


def test_submit_review_rolls_back_judgments_if_reviews_insert_fails(tmp_path):
    from app.contracts import NO_REVIEW_TOKEN

    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    dets1 = _seed_succeeded_report(store, 'r1', 'b1', 'a1', boxes=((1, 1, 8, 8),))

    with store.connect() as conn:
        conn.execute(
            "CREATE TRIGGER test_abort_reviews_insert BEFORE INSERT ON reviews "
            "BEGIN SELECT RAISE(ABORT, 'simulated reviews failure'); END"
        )

    with pytest.raises(sqlite3.IntegrityError, match='simulated reviews failure'):
        store.submit_review(
            'r1', 'a1', 'confirmed',
            reviewer='admin',
            detection_judgments={dets1[0]: 'confirmed'},
            expected_review_id=NO_REVIEW_TOKEN,
        )

    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM reviews').fetchone() == (0,)
        assert conn.execute('SELECT count(*) FROM review_detection_judgments').fetchone() == (0,)


def _create_v8_db(path, *, corrupt_cross_attempt=False, legacy_contradiction=False):
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            PRAGMA foreign_keys = ON;
            CREATE TABLE reports (id TEXT PRIMARY KEY, selection TEXT NOT NULL DEFAULT 'selected');
            CREATE TABLE batches (id TEXT PRIMARY KEY, active INTEGER NOT NULL);
            CREATE TABLE batch_items (batch_id TEXT NOT NULL, report_id TEXT NOT NULL, status TEXT NOT NULL, worker TEXT, PRIMARY KEY(batch_id, report_id));
            CREATE TABLE attempts (id TEXT PRIMARY KEY NOT NULL, batch_id TEXT NOT NULL, report_id TEXT NOT NULL, status TEXT NOT NULL, UNIQUE(id, report_id));
            CREATE TABLE attempt_coverage (attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), source_frames INTEGER NOT NULL, samples INTEGER NOT NULL, missed_bins INTEGER NOT NULL, last_source_timestamp_ms REAL, last_sample_timestamp_ms REAL, format_duration_seconds REAL, terminal_gap_seconds REAL, interval_seconds REAL NOT NULL, coverage_complete INTEGER NOT NULL);
            CREATE TABLE detections (id TEXT PRIMARY KEY NOT NULL, attempt_id TEXT NOT NULL REFERENCES attempts(id));
            CREATE TABLE reviews (
                id TEXT PRIMARY KEY NOT NULL,
                report_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL,
                disposition TEXT NOT NULL CHECK(disposition IN ('confirmed', 'no_confirmed_finding', 'needs_further_inspection')),
                reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, note TEXT,
                FOREIGN KEY(attempt_id, report_id) REFERENCES attempts(id, report_id)
            );
            CREATE TABLE review_detection_judgments (
                review_id TEXT NOT NULL REFERENCES reviews(id),
                detection_id TEXT NOT NULL REFERENCES detections(id),
                judgment TEXT NOT NULL CHECK(judgment IN ('confirmed', 'false_positive')),
                PRIMARY KEY(review_id, detection_id)
            );
            CREATE TRIGGER reviews_no_update BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END;
            CREATE TRIGGER reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END;
            CREATE TRIGGER review_judgments_no_update BEFORE UPDATE ON review_detection_judgments BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END;
            CREATE TRIGGER review_judgments_no_delete BEFORE DELETE ON review_detection_judgments BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END;

            INSERT INTO reports VALUES ('r1', 'selected'), ('r2', 'selected');
            INSERT INTO batches VALUES ('b1', 0);
            INSERT INTO batch_items VALUES ('b1', 'r1', 'queued', NULL), ('b1', 'r2', 'queued', NULL);
            INSERT INTO attempts VALUES ('a1', 'b1', 'r1', 'succeeded'), ('a2', 'b1', 'r2', 'succeeded');
            INSERT INTO detections VALUES ('d1', 'a1'), ('d2', 'a2');
        ''')
        disp = 'no_confirmed_finding' if legacy_contradiction else 'confirmed'
        conn.execute(
            "INSERT INTO reviews VALUES ('rev1', 'r1', 'a1', ?, 'admin', '2026-11-30T00:00:00Z', 'ok')",
            (disp,),
        )
        det = 'd2' if corrupt_cross_attempt else 'd1'
        conn.execute("INSERT INTO review_detection_judgments VALUES ('rev1', ?, 'confirmed')", (det,))
        conn.execute('PRAGMA user_version = 8')


def test_v8_to_v9_migration_preserves_valid_and_legacy_rows_and_fails_closed_on_corrupt(tmp_path, monkeypatch):
    rollback_path = tmp_path / 'rollback_v8.sqlite'
    _create_v8_db(rollback_path, corrupt_cross_attempt=False)

    def fail_v9(conn):
        conn.execute('CREATE TABLE transient_v9 (id TEXT)')
        raise RuntimeError('v9 upgrade failed')

    monkeypatch.setattr(BatchStore, '_upgrade_review_integrity', staticmethod(fail_v9))
    with pytest.raises(RuntimeError, match='v9 upgrade failed'):
        BatchStore(rollback_path).initialize()
    with sqlite3.connect(rollback_path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (8,)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='transient_v9'").fetchall() == []
        assert conn.execute('SELECT * FROM review_detection_judgments').fetchall() == [('rev1', 'd1', 'confirmed')]
    monkeypatch.undo()

    valid_path = tmp_path / 'valid_v8.sqlite'
    _create_v8_db(valid_path, corrupt_cross_attempt=False, legacy_contradiction=True)
    store = BatchStore(valid_path)
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        assert conn.execute(
            'SELECT review_id, attempt_id, detection_id, judgment FROM review_detection_judgments'
        ).fetchall() == [('rev1', 'a1', 'd1', 'confirmed')]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_detection_judgments VALUES ('rev1', 'a1', 'd1', 'false_positive')"
            )

    corrupt_path = tmp_path / 'corrupt_v8.sqlite'
    _create_v8_db(corrupt_path, corrupt_cross_attempt=True)
    with sqlite3.connect(corrupt_path) as conn:
        before_master = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises(RuntimeError, match='cross-attempt|judgment'):
        BatchStore(corrupt_path).initialize()
    with sqlite3.connect(corrupt_path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (8,)
        assert conn.execute('SELECT * FROM review_detection_judgments').fetchall() == [('rev1', 'd2', 'confirmed')]
        assert conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == before_master


def test_get_counters_two_connection_interleaving_is_snapshot_consistent(tmp_path):
    db_path = tmp_path / 'wal.sqlite'
    writer_store = BatchStore(db_path)
    writer_store.initialize()
    with writer_store.connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    _seed_report(writer_store, 'r1', key='1' * 64)

    paused = threading.Event()
    resume = threading.Event()
    reader_store = _InterleavedBatchStore(
        db_path, 'SELECT selection, count(*) FROM reports GROUP BY selection', paused, resume
    )

    result = {}

    def reader():
        result['counters'] = reader_store.get_counters()

    t = threading.Thread(target=reader)
    t.start()
    assert paused.wait(timeout=5.0)
    try:
        # Commit a new report on an independent connection while reader is mid-get_counters().
        _seed_report(writer_store, 'r2', key='2' * 64)
    finally:
        resume.set()
    t.join(timeout=5.0)

    counters = result['counters']
    assert counters['reports']['total'] == sum(counters['processing'].values())
    assert counters['reports']['total'] == 1
    assert counters['processing']['not_started'] == 1


def test_get_batch_status_two_connection_interleaving_is_snapshot_consistent(tmp_path):
    db_path = tmp_path / 'batch_wal.sqlite'
    writer_store = BatchStore(db_path)
    writer_store.initialize()
    with writer_store.connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    _seed_report(writer_store, 'r1', key='1' * 64)
    writer_store.select('r1')
    writer_store.start_batch('b1')

    paused = threading.Event()
    resume = threading.Event()
    reader_store = _InterleavedBatchStore(
        db_path, 'FROM batch_items i WHERE i.batch_id=?', paused, resume
    )

    result = {}

    def reader():
        result['status'] = reader_store.get_batch_status('b1')

    t = threading.Thread(target=reader)
    t.start()
    assert paused.wait(timeout=5.0)
    try:
        prov = AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'p')
        writer_store.claim_attempt(prov, 'w1')
        writer_store.publish_attempt('a1', 'w1', [])
    finally:
        resume.set()
    t.join(timeout=5.0)

    st = result['status']
    assert st['items'][0]['status'] == 'queued'
    assert st['counts']['queued'] == 1
    assert st['counts']['succeeded'] == 0


def test_list_batches_two_connection_interleaving_is_snapshot_consistent(tmp_path):
    db_path = tmp_path / 'list_batches_wal.sqlite'
    writer_store = BatchStore(db_path)
    writer_store.initialize()
    with writer_store.connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    _seed_succeeded_report(writer_store, 'r1', 'b1', 'a1', boxes=())
    _seed_report(writer_store, 'r2', key='2' * 64)
    writer_store.select('r2')

    paused = threading.Event()
    resume = threading.Event()
    reader_store = _InterleavedBatchStore(
        db_path, 'SELECT id FROM batches ORDER BY rowid DESC', paused, resume
    )

    result = {}

    def reader():
        result['batches'] = reader_store.list_batches()

    t = threading.Thread(target=reader)
    t.start()
    assert paused.wait(timeout=5.0)
    try:
        writer_store.start_batch('b2')
    finally:
        resume.set()
    t.join(timeout=5.0)

    listing = result['batches']
    assert [b['batch_id'] for b in listing['batches']] == ['b1']
    assert listing['active_batch_id'] is None


def test_get_report_results_two_connection_interleaving_is_snapshot_consistent(tmp_path):
    from app.contracts import NO_REVIEW_TOKEN

    db_path = tmp_path / 'results_wal.sqlite'
    writer_store = BatchStore(db_path)
    writer_store.initialize()
    with writer_store.connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    dets = _seed_succeeded_report(store=writer_store, report_id='r1', batch_id='b1', attempt_id='a1', boxes=((1, 1, 8, 8),))

    paused = threading.Event()
    resume = threading.Event()
    reader_store = _InterleavedBatchStore(
        db_path, 'FROM current_results c', paused, resume
    )

    result = {}

    def reader():
        result['res'] = reader_store.get_report_results('r1')

    t = threading.Thread(target=reader)
    t.start()
    assert paused.wait(timeout=5.0)
    try:
        writer_store.submit_review(
            'r1', 'a1', 'confirmed',
            reviewer='admin',
            detection_judgments={dets[0]: 'confirmed'},
            expected_review_id=NO_REVIEW_TOKEN,
            now=1000.0,
        )
    finally:
        resume.set()
    t.join(timeout=5.0)

    res = result['res']
    assert res['current_review'] is None
    assert res['review_history'] == []
    assert res['expected_review_id'] == NO_REVIEW_TOKEN


@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'negative-control'])
def test_get_counters_mid_review_interleaving_is_snapshot_consistent(tmp_path, suppress_begin):
    from app.contracts import NO_REVIEW_TOKEN

    db_path = tmp_path / 'counters_review_wal.sqlite'
    writer = BatchStore(db_path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    dets = _seed_succeeded_report(writer, 'r1', 'b1', 'a1')
    paused, resume = threading.Event(), threading.Event()

    class BufferedCursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class ReaderConnection:
        def __init__(self, conn):
            self.conn = conn

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def execute(self, sql, *args, **kwargs):
            if suppress_begin and sql.strip().upper() == 'BEGIN':
                return None
            cursor = self.conn.execute(sql, *args, **kwargs)
            if 'SELECT count(*) FROM reviews' in sql:
                row = cursor.fetchone()
                cursor.close()
                paused.set()
                assert resume.wait(5), 'reader timed out waiting for writer'
                return BufferedCursor(row)
            return cursor

        def __getattr__(self, name):
            return getattr(self.conn, name)

    class ReaderStore(BatchStore):
        def connect(self):
            return ReaderConnection(super().connect())

    reader = ReaderStore(db_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reader.get_counters)
        try:
            assert paused.wait(5), 'reader did not reach reviews count'
            writer.submit_review('r1', 'a1', 'confirmed', reviewer='admin',
                                 detection_judgments={dets[0]: 'confirmed'},
                                 expected_review_id=NO_REVIEW_TOKEN, now=1000.0)
        finally:
            resume.set()
        counters = future.result(timeout=5)

    assert counters['review']['total_review_records'] == 0
    assert counters['review']['not_reviewed'] == (0 if suppress_begin else 1)
    assert counters['review']['confirmed'] == (1 if suppress_begin else 0)
    assert counters['detections']['confirmed_box_total'] == (1 if suppress_begin else 0)
    assert counters['detections']['unmarked_box_total'] == (0 if suppress_begin else 1)


@pytest.mark.parametrize('existing_review', [False, True], ids=['no-review', 'existing-review'])
def test_concurrent_reviews_only_one_writer_succeeds(tmp_path, existing_review):
    from app.contracts import NO_REVIEW_TOKEN

    db_path = tmp_path / 'concurrent.sqlite'
    store = BatchStore(db_path)
    store.initialize()
    det = _seed_succeeded_report(store, 'r1', 'b1', 'a1')[0]
    token = NO_REVIEW_TOKEN
    if existing_review:
        token = store.submit_review('r1', 'a1', 'confirmed', reviewer='prior',
                                    detection_judgments={det: 'confirmed'},
                                    expected_review_id=token, now=999.0)['review_id']
    with store.connect() as conn:
        prior_reviews = conn.execute('SELECT * FROM reviews ORDER BY rowid').fetchall()
        prior_judgments = conn.execute('SELECT * FROM review_detection_judgments ORDER BY rowid').fetchall()

    a_locked, b_attempting, release = threading.Event(), threading.Event(), threading.Event()

    class WriterConnection:
        def __init__(self, conn, name):
            self.conn, self.name = conn, name

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def execute(self, sql, *args, **kwargs):
            is_begin = sql.strip().upper() == 'BEGIN IMMEDIATE'
            if is_begin and self.name == 'B':
                b_attempting.set()
            result = self.conn.execute(sql, *args, **kwargs)
            if is_begin and self.name == 'A':
                a_locked.set()
                assert release.wait(5), 'writer A timed out'
            return result

        def __getattr__(self, name):
            return getattr(self.conn, name)

    class WriterStore(BatchStore):
        def __init__(self, path, name):
            super().__init__(path)
            self.name = name

        def connect(self):
            return WriterConnection(super().connect(), self.name)

    def submit(name, verdict):
        try:
            return WriterStore(db_path, name).submit_review(
                'r1', 'a1', 'confirmed', reviewer=name,
                detection_judgments={det: verdict}, expected_review_id=token, now=1000.0)
        except BatchConflict as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(submit, 'A', 'confirmed')
        try:
            assert a_locked.wait(5), 'writer A did not acquire lock'
            b = pool.submit(submit, 'B', 'false_positive')
            assert b_attempting.wait(5), 'writer B did not attempt lock'
        finally:
            release.set()
        results = [a.result(timeout=5), b.result(timeout=5)]
    winners = [result for result in results if isinstance(result, dict)]
    conflicts = [result for result in results if isinstance(result, BatchConflict)]
    assert len(winners) == len(conflicts) == 1
    winner = winners[0]
    assert winner['reviewer'] == 'A'
    with store.connect() as conn:
        reviews = conn.execute('SELECT * FROM reviews ORDER BY rowid').fetchall()
        judgments = conn.execute('SELECT * FROM review_detection_judgments ORDER BY rowid').fetchall()
        assert reviews[:-1] == prior_reviews
        assert len(reviews) == len(prior_reviews) + 1
        assert judgments[:-1] == prior_judgments
        assert len(judgments) == len(prior_judgments) + 1
        assert conn.execute('SELECT detection_id, judgment FROM review_detection_judgments WHERE review_id=?',
                            (winner['review_id'],)).fetchall() == [(det, 'confirmed')]
    counters = store.get_counters()
    assert counters['review']['total_review_records'] == len(prior_reviews) + 1
    assert counters['review']['confirmed'] == 1
    assert counters['detections']['confirmed_box_total'] == 1


def test_list_reports_two_connection_interleaving_is_snapshot_consistent(tmp_path):
    db_path = tmp_path / 'list_reports_wal.sqlite'
    writer_store = BatchStore(db_path)
    writer_store.initialize()
    with writer_store.connect() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    dets = _seed_succeeded_report(writer_store, 'r1', 'b1', 'a1', boxes=((1, 1, 8, 8),))

    paused = threading.Event()
    resume = threading.Event()
    reader_store = _InterleavedBatchStore(
        db_path, 'FROM reports r', paused, resume
    )

    result = {}

    def reader():
        result['reports'] = reader_store.list_reports()

    t = threading.Thread(target=reader)
    t.start()
    assert paused.wait(timeout=5.0)
    try:
        _seed_succeeded_report(writer_store, 'r2', 'b2', 'a2', boxes=((2, 2, 9, 9), (3, 3, 10, 10)))
    finally:
        resume.set()
    t.join(timeout=5.0)

    items = result['reports']
    assert [r['id'] for r in items] == ['r1']
    assert items[0]['current_detection_count'] == len(dets)


@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'negative-control'])
@pytest.mark.parametrize('operation', ['batch_counts', 'get_processing_context'])
def test_remaining_readers_two_connection_snapshots(tmp_path, operation, suppress_begin):
    db_path = tmp_path / 'remaining-snapshots.sqlite'
    writer = BatchStore(db_path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    _seed_report(writer, 'r1', key='1' * 64)
    writer.select('r1')
    writer.start_batch('b1')
    if operation == 'get_processing_context':
        writer.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm1', 'w1', 'c1', 'd1', 'time-2.0s'), 'worker-1')
    paused, resume = threading.Event(), threading.Event()

    class BufferedCursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class ReaderConnection:
        def __init__(self, conn):
            self.conn = conn
            self.triggered = False

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def execute(self, sql, *args, **kwargs):
            if suppress_begin and sql.strip().upper() == 'BEGIN':
                return None
            cursor = self.conn.execute(sql, *args, **kwargs)
            trigger = ('SELECT 1 FROM batches WHERE id=?' if operation == 'batch_counts'
                       else 'SELECT a.batch_id, a.report_id')
            if not self.triggered and trigger in sql:
                self.triggered = True
                row = cursor.fetchone()
                cursor.close()
                paused.set()
                assert resume.wait(5), 'reader timed out waiting for writer'
                return BufferedCursor(row)
            return cursor

        def __getattr__(self, name):
            return getattr(self.conn, name)

    class ReaderStore(BatchStore):
        def connect(self):
            return ReaderConnection(super().connect())

    reader = ReaderStore(db_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reader.batch_counts, 'b1') if operation == 'batch_counts' else pool.submit(
            reader.get_processing_context, 'a1', 'worker-1')
        try:
            assert paused.wait(5), 'reader did not reach first query'
            if operation == 'batch_counts':
                writer.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm1', 'w1', 'c1', 'd1', 'time-2.0s'), 'worker-1')
            else:
                with writer.connect() as conn:
                    conn.execute("UPDATE reports SET video_storage_key=? WHERE id='r1'", ('2' * 64,))
        finally:
            resume.set()
        result = future.result(timeout=5)
    if operation == 'batch_counts':
        assert result['queued'] == (0 if suppress_begin else 1)
        assert result['processing'] == (1 if suppress_begin else 0)
        assert writer.batch_counts('b1')['processing'] == 1
    else:
        assert result['video_storage_key'] == (('2' if suppress_begin else '1') * 64)
        assert writer.get_processing_context('a1', 'worker-1')['video_storage_key'] == '2' * 64


@pytest.mark.parametrize('guard', ['stale_revision', 'contradictory_judgment'])
def test_review_guards_negative_controls_are_detected(tmp_path, monkeypatch, guard):
    import inspect
    import textwrap
    import app.batch_store as batch_store
    from app.contracts import NO_REVIEW_TOKEN

    writer = BatchStore(tmp_path / 'review-guard.sqlite')
    writer.initialize()
    detection = _seed_succeeded_report(writer, 'r1', 'b1', 'a1')[0]
    if guard == 'stale_revision':
        writer.submit_review('r1', 'a1', 'confirmed', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
        kwargs = dict(disposition='needs_further_inspection', expected_review_id=NO_REVIEW_TOKEN)
        error = BatchConflict
        original = "if expected_review_id == NO_REVIEW_TOKEN:"
        replacement = "if False:"
        # Suppress both the sentinel and regular stale-revision branches.
        original2 = "elif latest is None or latest[0] != expected_review_id:"
        replacement2 = "elif False:"
    else:
        kwargs = dict(disposition='no_confirmed_finding', expected_review_id=NO_REVIEW_TOKEN,
                      detection_judgments={detection: 'confirmed'})
        error = ValueError
        original = "if disposition == 'no_confirmed_finding' and any(v == 'confirmed' for v in judgments.values()):"
        replacement = "if False:"
    with pytest.raises(error):
        writer.submit_review('r1', 'a1', reviewer='admin', **kwargs)

    source = textwrap.dedent(inspect.getsource(BatchStore.submit_review))
    assert source.count(original) == 1
    source = source.replace(original, replacement, 1)
    if guard == 'stale_revision':
        assert source.count(original2) == 1
        source = source.replace(original2, replacement2, 1)
    namespace = dict(vars(batch_store))
    exec(compile(source, '<test-only-review-guard-mutant>', 'exec'), namespace)
    monkeypatch.setattr(BatchStore, 'submit_review', namespace['submit_review'])
    if guard == 'contradictory_judgment':
        # Isolate the API-level guard; the independently tested SQL trigger otherwise blocks the mutant.
        with writer.connect() as conn:
            conn.execute('DROP TRIGGER reviews_no_confirmed_judgment_on_no_finding')
    result = writer.submit_review('r1', 'a1', reviewer='admin', **kwargs)
    assert result['disposition'] == kwargs['disposition']
    with writer.connect() as conn:
        assert conn.execute('SELECT count(*) FROM reviews').fetchone()[0] == (2 if guard == 'stale_revision' else 1)


@pytest.mark.parametrize('token', [None, 7, '', '   ', pytest.param('omitted', id='omitted')])
def test_required_token_guard_isolated_negative_control(tmp_path, monkeypatch, token):
    import inspect
    import textwrap
    import app.batch_store as batch_store

    store = BatchStore(tmp_path / 'required-token.sqlite')
    store.initialize()
    kwargs = {} if token == 'omitted' else {'expected_review_id': token}
    with pytest.raises(ValueError, match='expected_review_id is required'):
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', **kwargs)

    source = textwrap.dedent(inspect.getsource(BatchStore.submit_review))
    guard = "if (expected_review_id is _UNSET or not isinstance(expected_review_id, str)\n            or not expected_review_id.strip()):"
    assert source.count(guard) == 1
    source = source.replace(guard, 'if False:', 1)

    class ReachedLengthCheck(Exception):
        pass

    def length_probe(value):
        raise ReachedLengthCheck

    namespace = dict(vars(batch_store), len=length_probe)
    exec(compile(source, '<required-token-mutant>', 'exec'), namespace)
    monkeypatch.setattr(BatchStore, 'submit_review', namespace['submit_review'])
    with pytest.raises(ReachedLengthCheck):
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', **kwargs)


def test_oversized_token_guard_isolated_negative_control(tmp_path, monkeypatch):
    import inspect
    import textwrap
    import app.batch_store as batch_store

    store = BatchStore(tmp_path / 'oversized-token.sqlite')
    store.initialize()
    _seed_succeeded_report(store, 'r1', 'b1', 'a1')
    kwargs = dict(reviewer='admin', expected_review_id='x' * 129)
    with pytest.raises(ValueError, match='expected_review_id exceeds 128 characters'):
        store.submit_review('r1', 'a1', 'confirmed', **kwargs)
    source = textwrap.dedent(inspect.getsource(BatchStore.submit_review))
    guard = 'if len(expected_review_id) > 128:'
    assert source.count(guard) == 1
    namespace = dict(vars(batch_store))
    exec(compile(source.replace(guard, 'if False:', 1), '<length-mutant>', 'exec'), namespace)
    monkeypatch.setattr(BatchStore, 'submit_review', namespace['submit_review'])
    with pytest.raises(BatchConflict, match='stale review revision'):
        store.submit_review('r1', 'a1', 'confirmed', **kwargs)


@pytest.mark.parametrize('case', ['sentinel_after_review', 'nonexistent_first_revision', 'stale_revision'])
def test_revision_branches_isolated_negative_controls(tmp_path, monkeypatch, case):
    import inspect
    import textwrap
    import app.batch_store as batch_store
    from app.contracts import NO_REVIEW_TOKEN

    store = BatchStore(tmp_path / 'revision-branch.sqlite')
    store.initialize()
    _seed_succeeded_report(store, 'r1', 'b1', 'a1')
    if case != 'nonexistent_first_revision':
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
    token = NO_REVIEW_TOKEN if case == 'sentinel_after_review' else 'nonexistent'
    kwargs = dict(reviewer='admin', expected_review_id=token)
    with pytest.raises(BatchConflict, match='concurrently updated' if case == 'sentinel_after_review' else 'stale review revision'):
        store.submit_review('r1', 'a1', 'needs_further_inspection', **kwargs)
    source = textwrap.dedent(inspect.getsource(BatchStore.submit_review))
    guard = 'if latest is not None:' if case == 'sentinel_after_review' else 'elif latest is None or latest[0] != expected_review_id:'
    replacement = 'if False:' if case == 'sentinel_after_review' else 'elif False:'
    assert source.count(guard) == 1
    namespace = dict(vars(batch_store))
    exec(compile(source.replace(guard, replacement, 1), '<revision-mutant>', 'exec'), namespace)
    monkeypatch.setattr(BatchStore, 'submit_review', namespace['submit_review'])
    result = store.submit_review('r1', 'a1', 'needs_further_inspection', **kwargs)
    assert result['disposition'] == 'needs_further_inspection'
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM reviews').fetchone()[0] == (1 if case == 'nonexistent_first_revision' else 2)


@pytest.mark.parametrize('operation', ['get_batch_status', 'list_batches', 'list_reports'])
@pytest.mark.parametrize('suppress_begin', [False, True], ids=['transaction', 'negative-control'])
def test_readers_suppressed_begin_negative_controls(tmp_path, operation, suppress_begin):
    db_path = tmp_path / 'reader-control.sqlite'
    writer = BatchStore(db_path)
    writer.initialize()
    with writer.connect() as conn:
        assert conn.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    if operation == 'get_batch_status':
        _seed_report(writer, 'r1')
        writer.select('r1')
        writer.start_batch('b1')
        trigger = 'FROM batch_items i WHERE i.batch_id=?'
    elif operation == 'list_batches':
        _seed_succeeded_report(writer, 'r1', 'b1', 'a1', boxes=())
        _seed_report(writer, 'r2')
        writer.select('r2')
        trigger = 'SELECT id FROM batches ORDER BY rowid DESC'
    else:
        _seed_succeeded_report(writer, 'r1', 'b1', 'a1')
        trigger = 'FROM reports r'

    paused, resume = threading.Event(), threading.Event()
    state = {'triggered': False, 'suppressed': 0}

    class BufferedCursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self, conn):
            self.conn = conn

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def execute(self, sql, *args, **kwargs):
            if suppress_begin and sql.strip().upper() == 'BEGIN':
                state['suppressed'] += 1
                return self.conn.execute('SELECT 1')
            cursor = self.conn.execute(sql, *args, **kwargs)
            if not state['triggered'] and trigger in sql:
                rows = cursor.fetchall()
                state['triggered'] = True
                paused.set()
                assert resume.wait(5), 'timed out waiting for concurrent writer'
                return BufferedCursor(rows)
            return cursor

        def __getattr__(self, name):
            return getattr(self.conn, name)

    class Reader(BatchStore):
        def connect(self):
            return Connection(super().connect())

    reader = Reader(db_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        if operation == 'get_batch_status':
            future = pool.submit(reader.get_batch_status, 'b1')
        else:
            future = pool.submit(getattr(reader, operation))
        assert paused.wait(5), 'reader did not reach interleaving point'
        try:
            if operation == 'get_batch_status':
                writer.claim_attempt(AttemptProvenance('r1', 'b1', 'a1', 'm', 'w', 'c', 'd', 'p'), 'w1')
                writer.publish_attempt('a1', 'w1', [])
            elif operation == 'list_batches':
                writer.start_batch('b2')
            else:
                with writer.connect() as conn:
                    conn.execute("INSERT INTO detections SELECT 'extra', attempt_id, frame_index, timestamp_ms, frame_width, frame_height, label, confidence, x1, y1, x2, y2 FROM detections WHERE id='a1:0:0'")
        finally:
            resume.set()
        result = future.result(timeout=5)
    assert state['triggered']
    assert state['suppressed'] == int(suppress_begin)
    if operation == 'get_batch_status':
        assert result['items'][0]['status'] == 'queued'
        assert result['counts']['succeeded'] == int(suppress_begin)
        assert writer.get_batch_status('b1')['counts']['succeeded'] == 1
    elif operation == 'list_batches':
        assert [batch['batch_id'] for batch in result['batches']] == ['b1']
        assert result['active_batch_id'] == ('b2' if suppress_begin else None)
        assert writer.list_batches()['active_batch_id'] == 'b2'
    else:
        assert [report['id'] for report in result] == ['r1']
        assert result[0]['current_detection_count'] == (2 if suppress_begin else 1)
        assert writer.list_reports()[0]['current_detection_count'] == 2
