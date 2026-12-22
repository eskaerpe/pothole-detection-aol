import sqlite3

import pytest

from app.batch_store import BatchStore


def test_v3_consent_migration_preserves_existing_data(tmp_path):
    path = tmp_path / 'db.sqlite'
    with sqlite3.connect(path) as conn:
        conn.executescript('''CREATE TABLE reports (id TEXT PRIMARY KEY);
            INSERT INTO reports VALUES ('old');
            CREATE TABLE report_consents (report_id TEXT PRIMARY KEY REFERENCES reports(id), consent INTEGER NOT NULL CHECK(consent = 1));
            INSERT INTO report_consents VALUES ('old', 1);
            PRAGMA user_version = 3;''')
    BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('SELECT * FROM report_consents').fetchall() == [('old', 1)]


def test_v3_consent_upgrade_failure_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / 'db.sqlite'
    with sqlite3.connect(path) as conn:
        conn.executescript('CREATE TABLE reports (id TEXT PRIMARY KEY); PRAGMA user_version = 3;')
    def fail(conn):
        conn.execute('CREATE TABLE transient_migration (id INTEGER)')
        raise RuntimeError('injected migration failure')
    monkeypatch.setattr(BatchStore, '_upgrade_consents', staticmethod(fail), raising=False)
    with pytest.raises(RuntimeError, match='injected'):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 3
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='transient_migration'").fetchall()


def test_initialize_versions_fresh_schema_and_is_idempotent(tmp_path):
    store = BatchStore(tmp_path / 'database.sqlite')
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_unversioned_foundation_is_upgraded_without_losing_data(tmp_path):
    path = tmp_path / 'database.sqlite'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            CREATE TABLE reports (id TEXT PRIMARY KEY, selection TEXT NOT NULL DEFAULT 'pending'
                CHECK(selection IN ('pending', 'selected', 'rejected')));
            INSERT INTO reports VALUES ('existing', 'selected');
        ''')
    store = BatchStore(path)
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('SELECT id, selection FROM reports').fetchall() == [('existing', 'selected')]


def test_future_schema_is_refused_without_modification(tmp_path):
    path = tmp_path / 'database.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute('PRAGMA user_version = 99')
    with pytest.raises(RuntimeError, match='schema version'):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 99
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []


def test_failed_upgrade_rolls_back_schema_and_version(tmp_path):
    path = tmp_path / 'database.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE batches (id TEXT PRIMARY KEY)')
    with pytest.raises(sqlite3.OperationalError):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 0
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='reports'").fetchall() == []


def test_v2_upgrade_preserves_existing_report_and_round_trips_metadata(tmp_path):
    path = tmp_path / 'database.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, selection TEXT NOT NULL DEFAULT 'pending')")
        conn.execute("INSERT INTO reports VALUES ('old', 'selected')")
        conn.execute('PRAGMA user_version = 2')
    store = BatchStore(path)
    store.initialize()
    store.initialize()
    assert store.get_report('old')['selection'] == 'selected'
    assert store.get_report('old')['road_location'] is None
    metadata = dict(road_location='Jalan A', observed_date='2026-11-27',
                    received_at='2026-11-28T00:00:00Z', video_storage_key='a' * 64,
                    original_filename='clip.mp4', size_bytes=123, duration_sec=3.5,
                    created_at='2026-11-28T00:00:00Z')
    store.add_report('new', **metadata)
    report = store.get_report('new')
    assert all(report[key] == value for key, value in metadata.items())
    assert report['selection'] == 'pending'
    assert store.get_report('missing') is None
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_v2_failed_upgrade_rolls_back_all_columns_and_version(tmp_path):
    path = tmp_path / 'database.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE reports (id TEXT PRIMARY KEY, observed_date TEXT)')
        conn.execute("INSERT INTO reports VALUES ('old', '2026-11-27')")
        conn.execute('PRAGMA user_version = 2')
    with pytest.raises(sqlite3.OperationalError):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 2
        assert [r[1] for r in conn.execute('PRAGMA table_info(reports)')] == ['id', 'observed_date']
        assert conn.execute('SELECT * FROM reports').fetchall() == [('old', '2026-11-27')]


def make_weak_v5(path, ref, detection_id='d'):
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE detections (id TEXT PRIMARY KEY)')
        conn.execute('INSERT INTO detections VALUES (?)', ('d',))
        conn.execute("""CREATE TABLE detection_evidence (
            detection_id TEXT PRIMARY KEY NOT NULL REFERENCES detections(id),
            evidence_ref TEXT NOT NULL CHECK(length(evidence_ref) = 64
                AND evidence_ref NOT GLOB '*[^0-9a-f]*'))""")
        conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', (detection_id, ref))
        conn.execute('PRAGMA user_version = 5')


def test_weak_v5_valid_data_is_preserved_and_constraint_strengthened(tmp_path):
    path = tmp_path / 'weak.sqlite'
    ref = 'a' * 64
    make_weak_v5(path, ref)
    store = BatchStore(path)
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        assert conn.execute('SELECT * FROM detection_evidence').fetchall() == [('d', ref)]
        for invalid in [ref + '\x00suffix', ref + '\x00', b'a' * 64]:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute('UPDATE detection_evidence SET evidence_ref=?', (invalid,))


@pytest.mark.parametrize('ref,detection_id', [('a' * 64 + '\x00suffix', 'd'), ('a' * 64, 'missing')])
def test_weak_v5_invalid_data_fails_closed_without_changes(tmp_path, ref, detection_id):
    path = tmp_path / 'weak.sqlite'
    make_weak_v5(path, ref, detection_id)
    with sqlite3.connect(path) as conn:
        before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises((RuntimeError, sqlite3.IntegrityError)):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (5,)
        assert conn.execute('SELECT * FROM detection_evidence').fetchall() == [(detection_id, ref)]
        assert conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == before


def test_weak_v5_trigger_creation_failure_rolls_back(tmp_path):
    path = tmp_path / 'weak.sqlite'
    make_weak_v5(path, 'a' * 64)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TRIGGER evidence_validate_update BEFORE UPDATE ON detection_evidence BEGIN SELECT 1; END")
        before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises(sqlite3.OperationalError):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (5,)
        assert conn.execute('SELECT * FROM detection_evidence').fetchall() == [('d', 'a' * 64)]
        assert conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == before


def test_v6_to_v7_upgrade_and_rollback(tmp_path, monkeypatch):
    path = tmp_path / 'v6.sqlite'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            CREATE TABLE reports (id TEXT PRIMARY KEY);
            CREATE TABLE attempts (id TEXT PRIMARY KEY);
            PRAGMA user_version = 6;
        ''')

    def fail_upgrade(conn):
        conn.execute('CREATE TABLE transient_v7 (id TEXT)')
        raise RuntimeError('v7 upgrade failed')

    monkeypatch.setattr(BatchStore, '_upgrade_worker_state', staticmethod(fail_upgrade))
    with pytest.raises(RuntimeError, match='v7 upgrade failed'):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (6,)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='transient_v7'").fetchall() == []

    monkeypatch.undo()
    BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'attempt_evidence', 'attempt_coverage', 'worker_leases', 'review_detection_judgments'}.issubset(tables)


def test_populated_v8_upgrade_preserves_data_and_unknown_coverage(tmp_path, monkeypatch):
    store = BatchStore(tmp_path / 'populated-v8.sqlite')
    # Stop the real migration chain immediately before v9 review integrity.
    with monkeypatch.context() as legacy:
        legacy.setattr(BatchStore, '_upgrade_review_integrity', staticmethod(lambda conn: None))
        store.initialize()

    timestamp = '2026-11-28T00:00:00Z'
    ref = 'a' * 64
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (8,)
        assert 'source_frames_is_lower_bound' not in {
            row[1] for row in conn.execute('PRAGMA table_info(attempt_coverage)')
        }
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE name='attempt_manifests'"
        ).fetchall() == []
        conn.execute('''INSERT INTO reports (
            id, selection, road_location, observed_date, received_at, video_storage_key,
            original_filename, size_bytes, duration_sec, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (
            'report', 'selected', 'Jalan Merdeka', '2026-11-27', timestamp, 'b' * 64,
            'road-survey.mp4', 8192, 3.5, timestamp,
        ))
        conn.execute('INSERT INTO report_consents VALUES (?, ?)', ('report', 1))
        conn.executemany('INSERT INTO batches VALUES (?, ?)', [
            ('completed-batch', 0),
            ('active-batch', 1),
        ])
        for batch, attempt, status, worker, finished in [
            ('completed-batch', 'succeeded-attempt', 'succeeded', 'old-worker', timestamp),
            ('active-batch', 'processing-attempt', 'processing', 'live-worker', None),
        ]:
            conn.execute('INSERT INTO batch_items VALUES (?, ?, ?, ?)',
                         (batch, 'report', 'processing', worker))
            conn.execute('INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                         (attempt, batch, 'report', status, worker, timestamp, finished, None))
            conn.execute('''INSERT INTO attempt_provenance (
                report_id, batch_id, attempt_id, model_id, weights_id, config_id,
                dataset_id, sampling_policy) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                         ('report', batch, attempt, 'fixture-detector', 'weights-v1',
                          'config-v1', 'fixture-dataset', 'time-interval:1s'))
        conn.execute('INSERT INTO current_results VALUES (?, ?)', ('report', 'succeeded-attempt'))
        conn.execute('INSERT INTO detections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     ('detection', 'succeeded-attempt', 30, 1000, 640, 480,
                      'pothole', 0.91, 10, 20, 110, 120))
        conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', ('detection', ref))
        conn.executemany('INSERT INTO attempt_evidence VALUES (?, ?, ?, ?)', [
            ('succeeded-attempt', 30, 1000, ref),
            ('processing-attempt', 0, 0, 'c' * 64),
        ])
        conn.executemany('INSERT INTO attempt_coverage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
            ('succeeded-attempt', 105, 4, 0, 3467, 3000, 3.5, 0.5, 1.0, 1),
            ('processing-attempt', 31, 1, 0, 1000, 0, 3.5, 2.5, 1.0, 0),
        ])
        conn.execute('''INSERT INTO worker_leases (
            singleton, worker, lease_token, claimed_at, heartbeat_at, lease_expires_at,
            attempt_id) VALUES (?, ?, ?, ?, ?, ?, ?)''',
                     (1, 'live-worker', 'lease-token', timestamp, timestamp,
                      '2026-11-28T00:00:30Z', 'processing-attempt'))
        for review, disposition, judgment in [
            ('review-confirmed', 'confirmed', 'false_positive'),
            ('review-cleared', 'no_confirmed_finding', 'confirmed'),
        ]:
            conn.execute('INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?, ?)',
                         (review, 'report', 'succeeded-attempt', disposition,
                          'inspector', timestamp, 'Legacy inspection'))
            # v8 permits contradictions; migration must preserve legacy history.
            conn.execute('INSERT INTO review_detection_judgments VALUES (?, ?, ?)',
                         (review, 'detection', judgment))
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )]
        columns = {table: [row[1] for row in conn.execute(f'PRAGMA table_info({table})')]
                   for table in tables}
        rows = {table: conn.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                for table in tables}
        assert all(rows.values())

    for _ in range(2):
        store.initialize()
        with store.connect() as conn:
            assert conn.execute('PRAGMA user_version').fetchone() == (11,)
            assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
            for table, original_columns in columns.items():
                actual = conn.execute(
                    f'SELECT {", ".join(original_columns)} FROM {table} ORDER BY rowid'
                ).fetchall()
                assert actual == rows[table], table
            assert conn.execute('''SELECT attempt_id, source_frames_is_lower_bound
                FROM attempt_coverage ORDER BY attempt_id''').fetchall() == [
                    ('processing-attempt', None), ('succeeded-attempt', None),
                ]
            assert conn.execute('SELECT * FROM attempt_manifests').fetchall() == []
            assert conn.execute('SELECT * FROM attempt_manifest_files').fetchall() == []
            assert conn.execute('''SELECT DISTINCT attempt_id
                FROM review_detection_judgments''').fetchall() == [('succeeded-attempt',)]
        counters = store.get_counters()
        # Active processing excludes the report from review eligibility, but its
        # last succeeded result and preserved judgment remain in detection totals.
        assert counters['review']['eligible_reports'] == 0
        assert counters['detections']['confirmed_box_total'] == 1
        with store.connect() as conn:
            conn.execute("UPDATE batches SET active=0 WHERE id='active-batch'")
        counters = store.get_counters()
        assert counters['review']['no_confirmed_finding'] == 1
        assert counters['detections']['confirmed_box_total'] == 1
        with store.connect() as conn:
            conn.execute("UPDATE batches SET active=1 WHERE id='active-batch'")
        result = store.get_report_results('report')
        assert result is not None
        assert result['current_result']['attempt_id'] == 'succeeded-attempt'
        assert {attempt['attempt_id'] for attempt in result['attempts']} == {
            'processing-attempt', 'succeeded-attempt',
        }
        for attempt in result['attempts']:
            assert attempt['coverage']['source_frames_is_lower_bound'] is None
            assert store.get_attempt_manifest(attempt['attempt_id']) is None
