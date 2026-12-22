"""Transactional store for batch snapshots, attempt evidence, coverage, and worker leases."""

from datetime import datetime, timezone
import math
import re
import secrets
import sqlite3
import time

from app.attempt_publication import bundle_token as _bundle_id
from app.contracts import AttemptProvenance, Detection, NO_REVIEW_TOKEN, transition
from app.upload_reconciliation import verify_ppm_bytes


_REF_RE = re.compile(r'[0-9a-f]{64}')
_UNSET = object()


def _utc_iso(timestamp=None):
    value = time.time() if timestamp is None else float(timestamp)
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def _valid_ref(ref):
    return isinstance(ref, str) and bool(_REF_RE.fullmatch(ref))


class BatchConflict(ValueError):
    pass


class ProcessingContextError(ValueError):
    pass


class BatchStore:
    def __init__(self, path):
        self.path = str(path)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn

    def initialize(self):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            if version > 11:
                raise RuntimeError(f'unsupported schema version: {version}')
            if version == 11:
                return
            if version == 10:
                self._upgrade_coverage_bounds(conn)
                return
            if version == 9:
                self._upgrade_publication_manifests(conn)
                return
            if version == 8:
                self._upgrade_review_integrity(conn)
                return
            if version == 7:
                self._upgrade_review_history(conn)
                return
            if version == 6:
                self._upgrade_worker_state(conn)
                return
            if version == 5:
                self._strengthen_evidence(conn)
                self._upgrade_worker_state(conn)
                return
            if version == 4:
                self._upgrade_evidence(conn)
                return
            if version == 3:
                self._upgrade_consents(conn)
                self._upgrade_evidence(conn)
                return
            if version == 2:
                self._upgrade_reports(conn)
                self._upgrade_consents(conn)
                self._upgrade_evidence(conn)
                return
            if version == 1:
                self._upgrade_provenance(conn)
                self._upgrade_reports(conn)
                self._upgrade_consents(conn)
                self._upgrade_evidence(conn)
                return
            schema = '''
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY,
                    selection TEXT NOT NULL DEFAULT 'pending'
                        CHECK(selection IN ('pending', 'selected', 'rejected'))
                );
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY,
                    active INTEGER NOT NULL CHECK(active IN (0, 1))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_batch
                    ON batches(active) WHERE active = 1;
                CREATE TABLE IF NOT EXISTS batch_items (
                    batch_id TEXT NOT NULL REFERENCES batches(id),
                    report_id TEXT NOT NULL REFERENCES reports(id),
                    status TEXT NOT NULL CHECK(status IN ('queued', 'processing')),
                    worker TEXT,
                    PRIMARY KEY(batch_id, report_id)
                );
                CREATE TABLE IF NOT EXISTS attempt_provenance (
                    attempt_id TEXT PRIMARY KEY,
                    report_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    weights_id TEXT NOT NULL,
                    config_id TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    sampling_policy TEXT NOT NULL,
                    FOREIGN KEY(batch_id, report_id) REFERENCES batch_items(batch_id, report_id)
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY NOT NULL,
                    batch_id TEXT NOT NULL,
                    report_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued', 'processing', 'succeeded', 'failed', 'interrupted')),
                    worker TEXT, started_at TEXT, finished_at TEXT, error TEXT,
                    UNIQUE(id, report_id),
                    FOREIGN KEY(batch_id, report_id) REFERENCES batch_items(batch_id, report_id)
                );
                CREATE TABLE IF NOT EXISTS current_results (
                    report_id TEXT PRIMARY KEY NOT NULL REFERENCES reports(id),
                    attempt_id TEXT NOT NULL,
                    FOREIGN KEY(attempt_id, report_id) REFERENCES attempts(id, report_id)
                );
                CREATE TABLE IF NOT EXISTS detections (
                    id TEXT PRIMARY KEY NOT NULL,
                    attempt_id TEXT NOT NULL REFERENCES attempts(id),
                    frame_index INTEGER NOT NULL CHECK(typeof(frame_index) = 'integer' AND frame_index >= 0),
                    timestamp_ms REAL NOT NULL CHECK(timestamp_ms >= 0 AND timestamp_ms < 1e999),
                    frame_width INTEGER NOT NULL CHECK(typeof(frame_width) = 'integer' AND frame_width > 0),
                    frame_height INTEGER NOT NULL CHECK(typeof(frame_height) = 'integer' AND frame_height > 0),
                    label TEXT NOT NULL CHECK(label = 'pothole'),
                    confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                    x1 REAL NOT NULL, y1 REAL NOT NULL, x2 REAL NOT NULL, y2 REAL NOT NULL,
                    CHECK(x1 >= 0 AND x1 < x2 AND x2 <= frame_width AND y1 >= 0 AND y1 < y2 AND y2 <= frame_height)
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY NOT NULL,
                    report_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    disposition TEXT NOT NULL CHECK(disposition IN ('confirmed', 'no_confirmed_finding', 'needs_further_inspection')),
                    reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, note TEXT,
                    FOREIGN KEY(attempt_id, report_id) REFERENCES attempts(id, report_id)
                );
                CREATE TRIGGER IF NOT EXISTS provenance_no_update
                    BEFORE UPDATE ON attempt_provenance BEGIN
                        SELECT RAISE(ABORT, 'immutable provenance');
                    END;
                CREATE TRIGGER IF NOT EXISTS provenance_no_delete
                    BEFORE DELETE ON attempt_provenance BEGIN
                        SELECT RAISE(ABORT, 'immutable provenance');
                    END;
            '''
            statement = ''
            for line in schema.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ''
            if statement.strip():
                raise RuntimeError('incomplete schema migration')
            self._upgrade_provenance(conn)
            self._upgrade_reports(conn)
            self._upgrade_consents(conn)
            self._upgrade_evidence(conn)

    @staticmethod
    def _upgrade_evidence(conn):
        conn.execute('''CREATE TABLE detection_evidence (
            detection_id TEXT PRIMARY KEY NOT NULL REFERENCES detections(id),
            evidence_ref TEXT NOT NULL CHECK(typeof(evidence_ref) = 'text'
                AND length(CAST(evidence_ref AS BLOB)) = 64
                AND length(evidence_ref) = 64
                AND evidence_ref NOT GLOB '*[^0-9a-f]*')
        )''')
        conn.execute('PRAGMA user_version = 5')
        BatchStore._strengthen_evidence(conn)
        BatchStore._upgrade_worker_state(conn)

    @staticmethod
    def _strengthen_evidence(conn):
        invalid = """typeof(evidence_ref) != 'text'
            OR length(CAST(evidence_ref AS BLOB)) != 64
            OR length(evidence_ref) != 64
            OR evidence_ref GLOB '*[^0-9a-f]*'
            OR evidence_ref IS NULL OR detection_id IS NULL"""
        if conn.execute(f'SELECT 1 FROM detection_evidence WHERE {invalid} LIMIT 1').fetchone():
            raise RuntimeError('invalid existing evidence reference')
        if conn.execute('PRAGMA foreign_key_check(detection_evidence)').fetchone():
            raise RuntimeError('invalid existing evidence association')
        for operation in ('INSERT', 'UPDATE'):
            conn.execute(f'''CREATE TRIGGER evidence_validate_{operation.lower()}
                BEFORE {operation} ON detection_evidence
                WHEN typeof(NEW.evidence_ref) != 'text'
                    OR length(CAST(NEW.evidence_ref AS BLOB)) != 64
                    OR length(NEW.evidence_ref) != 64
                    OR NEW.evidence_ref GLOB '*[^0-9a-f]*'
                    OR NEW.evidence_ref IS NULL OR NEW.detection_id IS NULL
                BEGIN SELECT RAISE(ABORT, 'invalid evidence reference'); END''')
        conn.execute('PRAGMA user_version = 6')

    @staticmethod
    def _upgrade_worker_state(conn):
        conn.execute('''CREATE TABLE IF NOT EXISTS attempt_evidence (
            attempt_id TEXT NOT NULL REFERENCES attempts(id),
            frame_index INTEGER NOT NULL CHECK(typeof(frame_index) = 'integer' AND frame_index >= 0),
            timestamp_ms REAL NOT NULL CHECK(timestamp_ms >= 0 AND timestamp_ms < 1e999),
            evidence_ref TEXT NOT NULL CHECK(typeof(evidence_ref) = 'text'
                AND length(CAST(evidence_ref AS BLOB)) = 64
                AND length(evidence_ref) = 64
                AND evidence_ref NOT GLOB '*[^0-9a-f]*'),
            PRIMARY KEY(attempt_id, frame_index)
        )''')
        for operation in ('INSERT', 'UPDATE'):
            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS attempt_evidence_validate_{operation.lower()}
                BEFORE {operation} ON attempt_evidence
                WHEN typeof(NEW.evidence_ref) != 'text'
                    OR length(CAST(NEW.evidence_ref AS BLOB)) != 64
                    OR length(NEW.evidence_ref) != 64
                    OR NEW.evidence_ref GLOB '*[^0-9a-f]*'
                    OR NEW.evidence_ref IS NULL OR NEW.attempt_id IS NULL
                BEGIN SELECT RAISE(ABORT, 'invalid evidence reference'); END''')
        conn.execute('''CREATE TABLE IF NOT EXISTS attempt_coverage (
            attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts(id),
            source_frames INTEGER NOT NULL CHECK(typeof(source_frames) = 'integer' AND source_frames > 0),
            samples INTEGER NOT NULL CHECK(typeof(samples) = 'integer' AND samples > 0),
            missed_bins INTEGER NOT NULL CHECK(typeof(missed_bins) = 'integer' AND missed_bins >= 0),
            last_source_timestamp_ms REAL NOT NULL CHECK(last_source_timestamp_ms >= 0 AND last_source_timestamp_ms < 1e999),
            last_sample_timestamp_ms REAL NOT NULL CHECK(last_sample_timestamp_ms >= 0 AND last_sample_timestamp_ms < 1e999),
            format_duration_seconds REAL NOT NULL CHECK(format_duration_seconds > 0 AND format_duration_seconds < 1e999),
            terminal_gap_seconds REAL NOT NULL CHECK(terminal_gap_seconds >= 0 AND terminal_gap_seconds < 1e999),
            interval_seconds REAL NOT NULL CHECK(interval_seconds > 0 AND interval_seconds < 1e999),
            coverage_complete INTEGER NOT NULL CHECK(coverage_complete IN (0, 1))
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS worker_leases (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            worker TEXT NOT NULL,
            attempt_id TEXT REFERENCES attempts(id),
            lease_token TEXT NOT NULL,
            claimed_at TEXT NOT NULL,
            heartbeat_at TEXT NOT NULL,
            lease_expires_at TEXT NOT NULL
        )''')
        conn.execute('PRAGMA user_version = 7')
        BatchStore._upgrade_review_history(conn)

    @staticmethod
    def _upgrade_review_history(conn):
        conn.execute('''CREATE TABLE IF NOT EXISTS review_detection_judgments (
            review_id TEXT NOT NULL REFERENCES reviews(id),
            detection_id TEXT NOT NULL REFERENCES detections(id),
            judgment TEXT NOT NULL CHECK(judgment IN ('confirmed', 'false_positive')),
            PRIMARY KEY(review_id, detection_id)
        )''')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'").fetchone():
            for operation in ('UPDATE', 'DELETE'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS reviews_no_{operation.lower()}
                    BEFORE {operation} ON reviews
                    BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END''')
        for operation in ('UPDATE', 'DELETE'):
            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS review_judgments_no_{operation.lower()}
                BEFORE {operation} ON review_detection_judgments
                BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END''')
        conn.execute('PRAGMA user_version = 8')
        BatchStore._upgrade_review_integrity(conn)

    @staticmethod
    def _upgrade_review_integrity(conn):
        reviews_cols = {r[1] for r in conn.execute('PRAGMA table_info(reviews)').fetchall()}
        detections_cols = {r[1] for r in conn.execute('PRAGMA table_info(detections)').fetchall()}
        has_reviews = 'id' in reviews_cols and 'attempt_id' in reviews_cols
        has_detections = 'id' in detections_cols and 'attempt_id' in detections_cols
        has_judgments = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_detection_judgments'"
        ).fetchone() is not None

        if has_judgments:
            has_rows = conn.execute('SELECT 1 FROM review_detection_judgments LIMIT 1').fetchone() is not None
            if has_rows and (not has_reviews or not has_detections):
                raise RuntimeError('review judgments require reviews and detections tables; migration refused')
            if has_reviews and has_detections:
                corrupt = conn.execute(
                    """SELECT 1
                       FROM review_detection_judgments j
                       LEFT JOIN reviews r ON r.id = j.review_id
                       LEFT JOIN detections d ON d.id = j.detection_id
                       WHERE r.id IS NULL OR d.id IS NULL OR r.attempt_id != d.attempt_id
                       LIMIT 1"""
                ).fetchone()
                if corrupt:
                    raise RuntimeError('invalid or cross-attempt review judgment; migration refused')

        if has_reviews:
            conn.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS reviews_id_attempt_idx ON reviews(id, attempt_id)'
            )
        if has_detections:
            conn.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS detections_id_attempt_idx ON detections(id, attempt_id)'
            )

        conn.execute(
            '''CREATE TABLE review_detection_judgments_v9 (
                review_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL,
                detection_id TEXT NOT NULL,
                judgment TEXT NOT NULL CHECK(judgment IN ('confirmed', 'false_positive')),
                PRIMARY KEY(review_id, detection_id),
                FOREIGN KEY(review_id, attempt_id) REFERENCES reviews(id, attempt_id) DEFERRABLE INITIALLY DEFERRED,
                FOREIGN KEY(detection_id, attempt_id) REFERENCES detections(id, attempt_id)
            )'''
        )
        if has_judgments and has_reviews:
            conn.execute(
                '''INSERT INTO review_detection_judgments_v9(review_id, attempt_id, detection_id, judgment)
                   SELECT j.review_id, r.attempt_id, j.detection_id, j.judgment
                   FROM review_detection_judgments j
                   JOIN reviews r ON r.id = j.review_id'''
            )
        if has_judgments:
            # A re-entered migration can retain a trigger on reviews that refers
            # to the table being rebuilt; SQLite validates it during rename.
            conn.execute('DROP TRIGGER IF EXISTS reviews_verify_preinserted_judgments')
            conn.execute('DROP TRIGGER IF EXISTS reviews_no_confirmed_judgment_on_no_finding')
            conn.execute('DROP TABLE review_detection_judgments')
        conn.execute('ALTER TABLE review_detection_judgments_v9 RENAME TO review_detection_judgments')

        for operation in ('UPDATE', 'DELETE'):
            conn.execute(
                f'''CREATE TRIGGER review_judgments_no_{operation.lower()}
                    BEFORE {operation} ON review_detection_judgments
                    BEGIN SELECT RAISE(ABORT, 'review history is immutable'); END'''
            )
        conn.execute(
            '''CREATE TRIGGER review_judgments_no_post_commit_insert
                BEFORE INSERT ON review_detection_judgments
                WHEN EXISTS (SELECT 1 FROM reviews WHERE id = NEW.review_id)
                BEGIN
                    SELECT RAISE(ABORT, 'review history is immutable; cannot add judgments to existing review');
                END'''
        )
        conn.execute(
            '''CREATE TRIGGER review_judgments_same_attempt
                BEFORE INSERT ON review_detection_judgments
                WHEN NOT EXISTS (
                    SELECT 1 FROM detections d
                    WHERE d.id = NEW.detection_id AND d.attempt_id = NEW.attempt_id
                )
                BEGIN
                    SELECT RAISE(ABORT, 'detection does not belong to attempt');
                END'''
        )
        if has_reviews:
            conn.execute(
                '''CREATE TRIGGER IF NOT EXISTS reviews_verify_preinserted_judgments
                    AFTER INSERT ON reviews
                    WHEN EXISTS (
                        SELECT 1
                        FROM review_detection_judgments j
                        LEFT JOIN detections d ON d.id = j.detection_id
                        WHERE j.review_id = NEW.id
                          AND (
                              j.attempt_id != NEW.attempt_id
                              OR d.id IS NULL
                              OR d.attempt_id != NEW.attempt_id
                          )
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'judgment attempt mismatch');
                    END'''
            )
            conn.execute(
                '''CREATE TRIGGER IF NOT EXISTS reviews_no_confirmed_judgment_on_no_finding
                    AFTER INSERT ON reviews
                    WHEN NEW.disposition = 'no_confirmed_finding'
                      AND EXISTS (
                          SELECT 1 FROM review_detection_judgments j
                          WHERE j.review_id = NEW.id AND j.judgment = 'confirmed'
                      )
                    BEGIN
                        SELECT RAISE(ABORT, 'no_confirmed_finding cannot include confirmed detection judgments');
                    END'''
            )
        conn.execute('PRAGMA user_version = 9')
        BatchStore._upgrade_publication_manifests(conn)

    @staticmethod
    def _upgrade_publication_manifests(conn):
        """Sealed manifest binding for attempt evidence bundles (schema v10).

        The manifest row is the database-side record of the sealed bundle: its
        canonical digest, byte length, and the exact file list with per-file
        byte length and SHA-256. It is written in the same transaction as the
        detections and the current-result pointer, and is immutable afterwards
        so a committed publication can never be re-described.
        """
        hex64 = ("typeof({0}) = 'text' AND length(CAST({0} AS BLOB)) = 64 "
                 "AND length({0}) = 64 AND {0} NOT GLOB '*[^0-9a-f]*'")
        hex32 = ("typeof({0}) = 'text' AND length(CAST({0} AS BLOB)) = 32 "
                 "AND length({0}) = 32 AND {0} NOT GLOB '*[^0-9a-f]*'")
        conn.execute(f'''CREATE TABLE IF NOT EXISTS attempt_manifests (
            attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts(id),
            manifest_version INTEGER NOT NULL CHECK(typeof(manifest_version) = 'integer'
                AND manifest_version >= 1),
            bundle_id TEXT NOT NULL CHECK({hex32.format('bundle_id')}),
            manifest_digest TEXT NOT NULL CHECK({hex64.format('manifest_digest')}),
            manifest_bytes INTEGER NOT NULL CHECK(typeof(manifest_bytes) = 'integer'
                AND manifest_bytes > 0),
            file_count INTEGER NOT NULL CHECK(typeof(file_count) = 'integer' AND file_count >= 0),
            total_bytes INTEGER NOT NULL CHECK(typeof(total_bytes) = 'integer' AND total_bytes >= 0),
            sealed_at TEXT NOT NULL
        )''')
        conn.execute(f'''CREATE TABLE IF NOT EXISTS attempt_manifest_files (
            attempt_id TEXT NOT NULL REFERENCES attempt_manifests(attempt_id),
            file_id TEXT NOT NULL CHECK({hex64.format('file_id')}),
            frame_index INTEGER NOT NULL CHECK(typeof(frame_index) = 'integer'
                AND frame_index >= 0),
            byte_length INTEGER NOT NULL CHECK(typeof(byte_length) = 'integer'
                AND byte_length > 0),
            sha256 TEXT NOT NULL CHECK({hex64.format('sha256')}),
            PRIMARY KEY(attempt_id, file_id),
            UNIQUE(attempt_id, frame_index)
        )''')
        for table in ('attempt_manifests', 'attempt_manifest_files'):
            for operation in ('UPDATE', 'DELETE'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                    BEFORE {operation} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'committed publication is immutable'); END''')
        conn.execute('PRAGMA user_version = 10')
        BatchStore._upgrade_coverage_bounds(conn)

    @staticmethod
    def _upgrade_coverage_bounds(conn):
        # NULL preserves uncertainty for rows created before the flag existed.
        columns = {row[1] for row in conn.execute('PRAGMA table_info(attempt_coverage)')}
        if 'source_frames_is_lower_bound' not in columns:
            conn.execute('''ALTER TABLE attempt_coverage ADD COLUMN
                            source_frames_is_lower_bound INTEGER DEFAULT NULL
                            CHECK(source_frames_is_lower_bound IN (0, 1))''')
        conn.execute('PRAGMA user_version = 11')

    @staticmethod
    def _upgrade_consents(conn):
        conn.execute('CREATE TABLE IF NOT EXISTS report_consents (report_id TEXT PRIMARY KEY REFERENCES reports(id), consent INTEGER NOT NULL CHECK(consent = 1))')
        conn.execute('PRAGMA user_version = 4')

    @staticmethod
    def _upgrade_reports(conn):
        for name, kind in (
            ('road_location', 'TEXT'), ('observed_date', 'TEXT'),
            ('received_at', 'TEXT'), ('video_storage_key', 'TEXT'),
            ('original_filename', 'TEXT'), ('size_bytes', 'INTEGER'),
            ('duration_sec', 'REAL'), ('rejection_reason', 'TEXT'),
            ('created_at', 'TEXT'),
        ):
            conn.execute(f'ALTER TABLE reports ADD COLUMN {name} {kind}')
        conn.execute('PRAGMA user_version = 3')

    @staticmethod
    def _upgrade_provenance(conn):
        invalid = conn.execute('''SELECT 1 FROM attempt_provenance p
            LEFT JOIN attempts a ON a.id=p.attempt_id AND a.batch_id=p.batch_id AND a.report_id=p.report_id
            WHERE a.id IS NULL LIMIT 1''').fetchone()
        if invalid:
            raise RuntimeError('unattached or mismatched attempt provenance; migration refused')
        conn.execute('''CREATE TRIGGER provenance_requires_attempt
            BEFORE INSERT ON attempt_provenance
            WHEN NOT EXISTS (SELECT 1 FROM attempts a WHERE a.id=NEW.attempt_id
                AND a.batch_id=NEW.batch_id AND a.report_id=NEW.report_id)
            BEGIN SELECT RAISE(ABORT, 'provenance requires matching attempt'); END''')
        conn.execute('''CREATE TRIGGER provenance_attempt_update_guard
            BEFORE UPDATE OF id, batch_id, report_id ON attempts
            WHEN EXISTS (SELECT 1 FROM attempt_provenance p WHERE p.attempt_id=OLD.id)
            BEGIN SELECT RAISE(ABORT, 'attempt provenance is immutable'); END''')
        conn.execute('''CREATE TRIGGER provenance_attempt_delete_guard
            BEFORE DELETE ON attempts
            WHEN EXISTS (SELECT 1 FROM attempt_provenance p WHERE p.attempt_id=OLD.id)
            BEGIN SELECT RAISE(ABORT, 'attempt provenance is immutable'); END''')
        conn.execute('PRAGMA user_version = 2')

    def record_provenance(self, record):
        if not isinstance(record, AttemptProvenance):
            raise ValueError('expected AttemptProvenance')
        with self.connect() as conn:
            conn.execute('''INSERT INTO attempt_provenance
                (report_id, batch_id, attempt_id, model_id, weights_id, config_id, dataset_id, sampling_policy)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', tuple(vars(record).values()))

    def get_provenance(self, attempt_id):
        with self.connect() as conn:
            row = conn.execute('''SELECT report_id, batch_id, attempt_id, model_id, weights_id,
                config_id, dataset_id, sampling_policy FROM attempt_provenance WHERE attempt_id=?''',
                (attempt_id,)).fetchone()
        return AttemptProvenance(*row) if row else None

    def add_report(self, report_id, *, road_location=None, observed_date=None,
                   received_at=None, video_storage_key=None, original_filename=None,
                   size_bytes=None, duration_sec=None, created_at=None):
        with self.connect() as conn:
            conn.execute('''INSERT INTO reports (id, road_location, observed_date, received_at,
                video_storage_key, original_filename, size_bytes, duration_sec, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (report_id, road_location, observed_date, received_at, video_storage_key,
                 original_filename, size_bytes, duration_sec, created_at))

    def get_report(self, report_id):
        with self.connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT * FROM reports WHERE id=?', (report_id,)).fetchone()
        return dict(row) if row else None

    def select(self, report_id):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT selection FROM reports WHERE id=?', (report_id,)).fetchone()
            if row is None:
                raise ValueError('report is not pending')
            if conn.execute(
                "SELECT 1 FROM batch_items i JOIN batches b ON b.id=i.batch_id WHERE i.report_id=? AND b.active=1 LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('report selection is locked in an active batch')
            if conn.execute(
                "SELECT 1 FROM attempts WHERE report_id=? AND status='succeeded' LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('already-succeeded report cannot enter a new batch')
            cursor = conn.execute("UPDATE reports SET selection='selected' WHERE id=? AND selection='pending'", (report_id,))
            if cursor.rowcount != 1:
                raise ValueError('report is not pending')

    def deselect(self, report_id):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT selection FROM reports WHERE id=?', (report_id,)).fetchone()
            if row is None:
                raise ValueError('report not found')
            if conn.execute(
                "SELECT 1 FROM batch_items i JOIN batches b ON b.id=i.batch_id WHERE i.report_id=? AND b.active=1 LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('report selection is locked in an active batch')
            if conn.execute(
                "SELECT 1 FROM attempts WHERE report_id=? AND status='succeeded' LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('already-succeeded report cannot be deselected')
            cursor = conn.execute("UPDATE reports SET selection='pending' WHERE id=? AND selection='selected'", (report_id,))
            if cursor.rowcount != 1:
                raise ValueError('report is not selected')

    def reject(self, report_id, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('rejection reason required')
        cleaned = reason.strip()
        if len(cleaned) > 500:
            raise ValueError('rejection reason exceeds 500 characters')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT selection FROM reports WHERE id=?', (report_id,)).fetchone()
            if row is None:
                raise ValueError('report not found')
            if conn.execute(
                "SELECT 1 FROM batch_items i JOIN batches b ON b.id=i.batch_id WHERE i.report_id=? AND b.active=1 LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('report selection is locked in an active batch')
            if conn.execute(
                "SELECT 1 FROM attempts WHERE report_id=? AND status='succeeded' LIMIT 1",
                (report_id,),
            ).fetchone():
                raise BatchConflict('already-succeeded report cannot be rejected')
            cursor = conn.execute(
                "UPDATE reports SET selection='rejected', rejection_reason=? WHERE id=? AND selection='pending'",
                (cleaned, report_id),
            )
            if cursor.rowcount != 1:
                raise ValueError('report is not pending')

    def start_batch(self, batch_id):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute('SELECT 1 FROM batches WHERE active=1').fetchone():
                raise BatchConflict('active batch already exists')
            selected = conn.execute(
                """SELECT r.id FROM reports r
                   WHERE r.selection='selected'
                     AND NOT EXISTS (
                         SELECT 1 FROM attempts a WHERE a.report_id=r.id AND a.status='succeeded'
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM current_results c
                         JOIN attempts a ON a.id=c.attempt_id
                         WHERE c.report_id=r.id AND a.status='succeeded'
                     )
                   ORDER BY r.id"""
            ).fetchall()
            if not selected:
                raise ValueError('no eligible selected reports')
            conn.execute('INSERT INTO batches(id, active) VALUES (?, 1)', (batch_id,))
            conn.executemany("INSERT INTO batch_items VALUES (?, ?, 'queued', NULL)", [(batch_id, row[0]) for row in selected])

    def members(self, batch_id):
        with self.connect() as conn:
            return [row[0] for row in conn.execute('SELECT report_id FROM batch_items WHERE batch_id=? ORDER BY report_id', (batch_id,))]

    def claim(self, batch_id, worker):
        if not worker:
            raise ValueError('worker identity required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT 1 FROM batch_items WHERE status='processing'").fetchone():
                return None
            row = conn.execute("SELECT i.report_id FROM batch_items i JOIN batches b ON b.id=i.batch_id WHERE i.batch_id=? AND b.active=1 AND i.status='queued' AND i.worker IS NULL AND NOT EXISTS (SELECT 1 FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id) ORDER BY i.report_id LIMIT 1", (batch_id,)).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE batch_items SET status='processing', worker=? WHERE batch_id=? AND report_id=? AND status='queued'", (worker, batch_id, row[0]))
            return row[0]

    def release_legacy_claim(self, batch_id, report_id, worker):
        """Release an attempt-less legacy claim after its worker is known stopped."""
        if not worker:
            raise ValueError('worker identity required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            result = conn.execute("""UPDATE batch_items SET status='queued', worker=NULL
                WHERE batch_id=? AND report_id=? AND worker=? AND status='processing'
                AND EXISTS (SELECT 1 FROM batches WHERE id=? AND active=1)
                AND NOT EXISTS (SELECT 1 FROM attempts WHERE batch_id=? AND report_id=?)""",
                (batch_id, report_id, worker, batch_id, batch_id, report_id))
            if result.rowcount != 1:
                raise BatchConflict('no matching attempt-less active claim')


    def claim_attempt(self, record, worker):
        if not isinstance(record, AttemptProvenance) or not isinstance(worker, str) or not worker.strip():
            raise ValueError('provenance and worker identity required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT 1 FROM batch_items WHERE status='processing'").fetchone():
                raise BatchConflict('another item is processing')
            item = conn.execute("SELECT i.status FROM batch_items i JOIN batches b ON b.id=i.batch_id WHERE i.batch_id=? AND i.report_id=? AND b.active=1", (record.batch_id, record.report_id)).fetchone()
            prior = conn.execute('SELECT 1 FROM attempts WHERE batch_id=? AND report_id=? LIMIT 1', (record.batch_id, record.report_id)).fetchone()
            marker = conn.execute('SELECT worker FROM batch_items WHERE batch_id=? AND report_id=?', (record.batch_id, record.report_id)).fetchone()
            if item != ('queued',) or (prior and marker != ('retry',)):
                raise BatchConflict('item is not queued in an active batch')
            conn.execute("INSERT INTO attempts(id,batch_id,report_id,status,worker,started_at) VALUES (?,?,?,'processing',?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))", (record.attempt_id, record.batch_id, record.report_id, worker))
            conn.execute("INSERT INTO attempt_provenance(report_id,batch_id,attempt_id,model_id,weights_id,config_id,dataset_id,sampling_policy) VALUES (?,?,?,?,?,?,?,?)", tuple(vars(record).values()))
            conn.execute("UPDATE batch_items SET status='processing',worker=? WHERE batch_id=? AND report_id=?", (worker, record.batch_id, record.report_id))

    @staticmethod
    def _active_processing_row(conn, attempt_id, worker, lease_token=None, *, require_provenance=True, now=None):
        prov_join = (
            "JOIN attempt_provenance p ON p.attempt_id=a.id AND p.batch_id=a.batch_id AND p.report_id=a.report_id "
            if require_provenance else ""
        )
        row = conn.execute(
            f"""SELECT a.batch_id, a.report_id
               FROM attempts a
               {prov_join}
               JOIN batch_items i ON i.batch_id=a.batch_id AND i.report_id=a.report_id
               JOIN batches b ON b.id=a.batch_id
               WHERE a.id=? AND a.worker=? AND a.status='processing'
                 AND i.status='processing' AND i.worker=? AND b.active=1
                 AND a.rowid=(SELECT max(rowid) FROM attempts WHERE batch_id=a.batch_id AND report_id=a.report_id)""",
            (attempt_id, worker, worker),
        ).fetchone()
        if row is None:
            raise BatchConflict('attempt is stale or not owned by worker')
        if lease_token is not None:
            now_iso = _utc_iso(now)
            lease = conn.execute(
                "SELECT 1 FROM worker_leases WHERE singleton=1 AND worker=? AND attempt_id=? AND lease_token=? AND lease_expires_at > ?",
                (worker, attempt_id, lease_token, now_iso),
            ).fetchone()
            if lease is None:
                raise BatchConflict('worker lease expired or does not own this attempt')
        return row

    @staticmethod
    def _normalize_frame_evidence(frame_evidence):
        entries = []
        for entry in frame_evidence:
            if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                raise ValueError('frame evidence requires (frame_index, timestamp_ms, evidence_ref)')
            frame_index, timestamp_ms, ref = entry
            if (type(frame_index) is not int or frame_index < 0
                    or type(timestamp_ms) not in (int, float) or not math.isfinite(timestamp_ms) or timestamp_ms < 0
                    or not _valid_ref(ref)):
                raise ValueError('invalid frame evidence entry')
            entries.append((frame_index, float(timestamp_ms), ref))
        return entries

    @staticmethod
    def _store_attempt_artifacts(conn, attempt_id, frame_entries, coverage):
        for frame_index, timestamp_ms, ref in frame_entries:
            conn.execute(
                'INSERT OR REPLACE INTO attempt_evidence(attempt_id, frame_index, timestamp_ms, evidence_ref) VALUES (?, ?, ?, ?)',
                (attempt_id, frame_index, timestamp_ms, ref),
            )
        if coverage is not None:
            conn.execute(
                '''INSERT OR REPLACE INTO attempt_coverage(
                    attempt_id, source_frames, samples, missed_bins,
                    last_source_timestamp_ms, last_sample_timestamp_ms,
                    format_duration_seconds, terminal_gap_seconds,
                    interval_seconds, coverage_complete, source_frames_is_lower_bound
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    attempt_id, coverage.source_frames, coverage.samples, coverage.missed_bins,
                    coverage.last_source_timestamp_ms, coverage.last_sample_timestamp_ms,
                    coverage.format_duration_seconds, coverage.terminal_gap_seconds,
                    coverage.interval_seconds, 1 if coverage.coverage_complete() else 0,
                    (None if getattr(coverage, 'source_frames_is_lower_bound', None) is None
                     else int(coverage.source_frames_is_lower_bound)),
                ),
            )

    def get_processing_context(self, attempt_id, worker, *, lease_token=None, now=None):
        with self.connect() as conn:
            conn.execute('BEGIN')
            batch_id, report_id = self._active_processing_row(
                conn, attempt_id, worker, lease_token, now=now
            )
            report = conn.execute(
                """SELECT r.video_storage_key, c.consent
                   FROM reports r
                   LEFT JOIN report_consents c ON c.report_id=r.id
                   WHERE r.id=?""",
                (report_id,),
            ).fetchone()
            if report is None:
                raise ProcessingContextError('report is missing')
            if report[1] != 1:
                raise ProcessingContextError('report consent is missing or invalid')
            if not _valid_ref(report[0]):
                raise ProcessingContextError('report source video is missing')
            prov = conn.execute(
                """SELECT report_id, batch_id, attempt_id, model_id, weights_id, config_id, dataset_id, sampling_policy
                   FROM attempt_provenance WHERE attempt_id=?""",
                (attempt_id,),
            ).fetchone()
        return {
            'attempt_id': attempt_id,
            'batch_id': batch_id,
            'report_id': report_id,
            'video_storage_key': report[0],
            'provenance': AttemptProvenance(*prov),
        }

    def publish_verified_attempt(self, attempt_id, worker, detections, *,
                                 coverage, frame_evidence, evidence_store,
                                 manifest=None, lease_token=None, now=None):
        """Mandatory production publication boundary enforcing coverage, evidence, and ownership."""
        if coverage is None:
            raise ValueError('coverage report is required for verified publication')
        if not frame_evidence:
            raise ValueError('frame_evidence is required for verified publication')
        if evidence_store is None or not callable(getattr(evidence_store, 'read', None)):
            raise ValueError('evidence_store with read() is required for verified publication')
        return self.publish_attempt(
            attempt_id, worker, detections,
            coverage=coverage, frame_evidence=frame_evidence,
            evidence_store=evidence_store, manifest=manifest,
            lease_token=lease_token, now=now,
        )

    def publish_attempt(self, attempt_id, worker, detections, *,
                        coverage=None, frame_evidence=(), evidence_store=None,
                        manifest=None, lease_token=None, now=None):
        """Publish optional opaque references atomically with detections.

        Database-level primitive: callers needing verified production invariants
        must call publish_verified_attempt(). SQLite and filesystem do not share
        a transaction; evidence files must exist and verify before DB commit.
        Format checks do not establish cryptographic integrity or provenance.
        """
        frame_entries = self._normalize_frame_evidence(frame_evidence)
        if coverage is not None:
            if not hasattr(coverage, 'coverage_complete') or not coverage.coverage_complete():
                raise ValueError('incomplete temporal coverage cannot be published as succeeded')
            if frame_entries and len(frame_entries) != coverage.samples:
                raise ValueError('frame_evidence count must match coverage.samples')
            if evidence_store is not None and len(frame_entries) != coverage.samples:
                raise ValueError('verified publication requires frame_evidence for every sample')
        frame_map = {}
        prev_idx = -1
        prev_ts = -1.0
        for idx, ts, ref in frame_entries:
            if idx <= prev_idx or ts < prev_ts:
                raise ValueError('frame_evidence must have strictly increasing indices and nondecreasing timestamps')
            prev_idx, prev_ts = idx, ts
            frame_map[idx] = (ts, ref)
        if evidence_store is not None:
            if not frame_entries:
                raise ValueError('frame_evidence is required when evidence_store is verified')
            for _, _, ref in frame_entries:
                try:
                    if not verify_ppm_bytes(evidence_store.read(ref)):
                        raise ValueError('invalid PPM evidence')
                except (OSError, ValueError) as exc:
                    raise ValueError('evidence verification failed') from exc
        manifest_files = self._manifest_files(attempt_id, frame_entries, manifest)
        entries = []
        for entry in detections:
            if not isinstance(entry, (tuple, list)) or len(entry) not in (2, 3):
                raise ValueError('detection entries require an ID, detection and optional evidence reference')
            key, detection = entry[:2]
            ref = entry[2] if len(entry) == 3 else None
            if (not isinstance(key, str) or not key.strip() or not isinstance(detection, Detection)
                    or (ref is not None and not _valid_ref(ref))):
                raise ValueError('invalid detection or evidence reference')
            if frame_map:
                if detection.frame.index not in frame_map:
                    raise ValueError('detection frame index missing from frame_evidence')
                expected_ts, expected_ref = frame_map[detection.frame.index]
                if detection.frame.timestamp_ms != expected_ts or ref != expected_ref:
                    raise ValueError('detection metadata or evidence_ref does not match frame_evidence')
            if evidence_store is not None and ref is None:
                raise ValueError('verified publication requires evidence reference per detection')
            entries.append((key, detection, ref))
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = self._active_processing_row(conn, attempt_id, worker, lease_token,
                                              now=now() if callable(now) else now)
            for key, detection, ref in entries:
                frame = detection.frame
                conn.execute('INSERT INTO detections VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                    (key, attempt_id, frame.index, frame.timestamp_ms, frame.width, frame.height,
                     detection.label, detection.confidence, *detection.box))
                if ref is not None:
                    conn.execute('INSERT INTO detection_evidence VALUES (?, ?)', (key, ref))
            self._store_attempt_artifacts(conn, attempt_id, frame_entries, coverage)
            self._store_manifest(conn, attempt_id, manifest, manifest_files)
            conn.execute("UPDATE attempts SET status='succeeded',finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (attempt_id,))
            conn.execute("INSERT INTO current_results(report_id,attempt_id) VALUES(?,?) ON CONFLICT(report_id) DO UPDATE SET attempt_id=excluded.attempt_id", (row[1], attempt_id))
            conn.execute("UPDATE batch_items SET status='queued',worker=NULL WHERE batch_id=? AND report_id=?", row)
            if lease_token is not None:
                conn.execute('UPDATE worker_leases SET attempt_id=NULL WHERE singleton=1 AND worker=? AND lease_token=?', (worker, lease_token))

    @staticmethod
    def _manifest_files(attempt_id, frame_entries, manifest):
        """Bind frame evidence to a sealed manifest, or None for legacy publication.

        A sealed manifest must describe exactly the frames being published: same
        attempt, same file set, same frame indices. Anything else is a caller
        error and is rejected before any transaction opens, so a rejected
        publication can never leave a partial binding behind.
        """
        if manifest is None:
            return None
        if getattr(manifest, 'attempt_id', None) != attempt_id:
            raise ValueError('manifest attempt mismatch')
        if not isinstance(getattr(manifest, 'files', None), tuple):
            raise ValueError('invalid manifest binding')
        by_id = {entry.file_id: entry for entry in manifest.files}
        if len(by_id) != len(manifest.files) or len(by_id) != len(frame_entries):
            raise ValueError('manifest file association does not match frame evidence')
        bound = []
        for frame_index, _, ref in frame_entries:
            entry = by_id.get(ref)
            if entry is None or entry.frame_index != frame_index:
                raise ValueError('manifest file association does not match frame evidence')
            bound.append(entry)
        return bound

    @staticmethod
    def _store_manifest(conn, attempt_id, manifest, bound):
        if manifest is None:
            return
        conn.execute(
            'INSERT INTO attempt_manifests(attempt_id, manifest_version, bundle_id, '
            'manifest_digest, manifest_bytes, file_count, total_bytes, sealed_at) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (attempt_id, int(getattr(manifest, 'version', 1)),
             _bundle_id(attempt_id), manifest.digest, len(manifest.to_bytes()),
             len(bound), sum(entry.byte_length for entry in bound), _utc_iso()),
        )
        for entry in bound:
            conn.execute(
                'INSERT INTO attempt_manifest_files(attempt_id, file_id, frame_index, '
                'byte_length, sha256) VALUES (?,?,?,?,?)',
                (attempt_id, entry.file_id, entry.frame_index, entry.byte_length, entry.sha256),
            )

    def get_attempt_manifest(self, attempt_id):
        """Return the committed manifest binding for an attempt, or None if unbound."""
        with self.connect() as conn:
            row = conn.execute(
                'SELECT manifest_version, bundle_id, manifest_digest, manifest_bytes, '
                'file_count, total_bytes, sealed_at FROM attempt_manifests WHERE attempt_id=?',
                (attempt_id,),
            ).fetchone()
            if row is None:
                return None
            files = conn.execute(
                'SELECT file_id, frame_index, byte_length, sha256 FROM attempt_manifest_files '
                'WHERE attempt_id=? ORDER BY frame_index', (attempt_id,),
            ).fetchall()
        return {
            'attempt_id': attempt_id,
            'manifest_version': row[0],
            'bundle_id': row[1],
            'manifest_digest': row[2],
            'manifest_bytes': row[3],
            'file_count': row[4],
            'total_bytes': row[5],
            'sealed_at': row[6],
            'files': [
                {'file_id': file_id, 'frame_index': frame_index,
                 'byte_length': byte_length, 'sha256': sha256}
                for file_id, frame_index, byte_length, sha256 in files
            ],
        }

    def finish_attempt(self, attempt_id, worker, status, error=None):
        self.fail_attempt_with_evidence(attempt_id, worker, status, error)

    def fail_attempt_with_evidence(self, attempt_id, worker, status, error=None, *,
                                   frame_evidence=(), coverage=None, manifest=None, lease_token=None, now=None):
        if status not in ('failed', 'interrupted') or not isinstance(error, str) or not error.strip():
            raise ValueError('invalid outcome or error')
        frame_entries = self._normalize_frame_evidence(frame_evidence)
        manifest_files = self._manifest_files(attempt_id, frame_entries, manifest)
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = self._active_processing_row(
                conn, attempt_id, worker, lease_token, require_provenance=False,
                now=now() if callable(now) else now,
            )
            self._store_attempt_artifacts(conn, attempt_id, frame_entries, coverage)
            self._store_manifest(conn, attempt_id, manifest, manifest_files)
            conn.execute("UPDATE attempts SET status=?,error=?,finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (status, error, attempt_id))
            conn.execute("UPDATE batch_items SET status='queued',worker=NULL WHERE batch_id=? AND report_id=?", row)
            if lease_token is not None:
                conn.execute('UPDATE worker_leases SET attempt_id=NULL WHERE singleton=1 AND worker=? AND lease_token=?', (worker, lease_token))

    def retry_attempt(self, attempt_id):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute("SELECT a.batch_id,a.report_id FROM attempts a JOIN batches b ON b.id=a.batch_id WHERE a.id=? AND a.status IN ('failed','interrupted') AND b.active=1 AND a.rowid=(SELECT max(rowid) FROM attempts WHERE batch_id=a.batch_id AND report_id=a.report_id)", (attempt_id,)).fetchone()
            if row is None:
                raise BatchConflict('attempt cannot be retried')
            if conn.execute("UPDATE batch_items SET worker='retry' WHERE batch_id=? AND report_id=? AND status='queued' AND worker IS NULL", row).rowcount != 1:
                raise BatchConflict('retry already queued or item is not available')

    @staticmethod
    def _batch_counts(conn, batch_id):
        if not conn.execute('SELECT 1 FROM batches WHERE id=?', (batch_id,)).fetchone():
            raise ValueError('unknown batch')
        rows = conn.execute(
            "SELECT CASE WHEN i.worker='retry' THEN 'queued' ELSE COALESCE((SELECT status FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id ORDER BY a.rowid DESC LIMIT 1), i.status) END, count(*) FROM batch_items i WHERE i.batch_id=? GROUP BY 1",
            (batch_id,),
        ).fetchall()
        counts = dict.fromkeys(('queued', 'processing', 'succeeded', 'failed', 'interrupted'), 0)
        counts.update(rows)
        return counts

    def batch_counts(self, batch_id):
        with self.connect() as conn:
            conn.execute('BEGIN')
            return self._batch_counts(conn, batch_id)

    def close_batch(self, batch_id):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            open_item = conn.execute("SELECT 1 FROM batch_items i WHERE i.batch_id=? AND (i.status='processing' OR i.worker='retry' OR NOT EXISTS (SELECT 1 FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id AND a.status IN ('succeeded','failed','interrupted')))", (batch_id,)).fetchone()
            if open_item or conn.execute('UPDATE batches SET active=0 WHERE id=? AND active=1', (batch_id,)).rowcount != 1:
                raise BatchConflict('batch is not active or has open work')

    def active_batch_id(self):
        with self.connect() as conn:
            row = conn.execute('SELECT id FROM batches WHERE active=1').fetchone()
        return row[0] if row else None

    def _get_batch_status(self, conn, batch_id):
        batch = conn.execute('SELECT id, active FROM batches WHERE id=?', (batch_id,)).fetchone()
        if batch is None:
            return None
        items = []
        rows = conn.execute(
            """SELECT i.report_id, i.status, i.worker,
                      (SELECT a.id FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id ORDER BY a.rowid DESC LIMIT 1),
                      (SELECT a.status FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id ORDER BY a.rowid DESC LIMIT 1),
                      (SELECT a.error FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id ORDER BY a.rowid DESC LIMIT 1)
               FROM batch_items i WHERE i.batch_id=? ORDER BY i.report_id""",
            (batch_id,),
        ).fetchall()
        for report_id, item_status, item_worker, attempt_id, attempt_status, error in rows:
            effective = 'queued' if item_worker == 'retry' else (attempt_status or item_status)
            items.append({
                'report_id': report_id,
                'status': effective,
                'latest_attempt_id': attempt_id,
                'latest_attempt_status': attempt_status,
                'error': error,
            })
        counts = self._batch_counts(conn, batch_id)
        return {'batch_id': batch[0], 'active': bool(batch[1]), 'counts': counts, 'items': items}

    def get_batch_status(self, batch_id):
        with self.connect() as conn:
            conn.execute('BEGIN')
            return self._get_batch_status(conn, batch_id)

    def acquire_worker_lease(self, worker, lease_token, *, ttl_seconds=30.0, now=None):
        if (not isinstance(worker, str) or not worker.strip()
                or not isinstance(lease_token, str) or not lease_token.strip()
                or type(ttl_seconds) not in (int, float) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0):
            raise ValueError('valid worker, lease_token, and positive ttl_seconds required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = time.time() if now is None else float(now() if callable(now) else now)
            now_iso = _utc_iso(current)
            expires_iso = _utc_iso(current + ttl_seconds)
            existing = conn.execute(
                'SELECT worker, lease_token, lease_expires_at FROM worker_leases WHERE singleton=1'
            ).fetchone()
            if existing is not None and existing[2] > now_iso and existing[1] != lease_token:
                raise BatchConflict('active worker lease already held')
            conn.execute(
                '''INSERT INTO worker_leases(singleton, worker, attempt_id, lease_token, claimed_at, heartbeat_at, lease_expires_at)
                   VALUES (1, ?, NULL, ?, ?, ?, ?)
                   ON CONFLICT(singleton) DO UPDATE SET
                       worker=excluded.worker, attempt_id=NULL, lease_token=excluded.lease_token,
                       claimed_at=excluded.claimed_at, heartbeat_at=excluded.heartbeat_at,
                       lease_expires_at=excluded.lease_expires_at''',
                (worker, lease_token, now_iso, now_iso, expires_iso),
            )

    def renew_worker_lease(self, worker, lease_token, *, ttl_seconds=30.0, attempt_id=None, now=None):
        if type(ttl_seconds) not in (int, float) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError('positive ttl_seconds required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = time.time() if now is None else float(now() if callable(now) else now)
            now_iso = _utc_iso(current)
            expires_iso = _utc_iso(current + ttl_seconds)
            if attempt_id is None:
                cursor = conn.execute(
                    'UPDATE worker_leases SET heartbeat_at=?, lease_expires_at=? WHERE singleton=1 AND worker=? AND lease_token=? AND lease_expires_at > ?',
                    (now_iso, expires_iso, worker, lease_token, now_iso),
                )
            else:
                cursor = conn.execute(
                    'UPDATE worker_leases SET heartbeat_at=?, lease_expires_at=? WHERE singleton=1 AND worker=? AND lease_token=? AND attempt_id=? AND lease_expires_at > ?',
                    (now_iso, expires_iso, worker, lease_token, attempt_id, now_iso),
                )
            if cursor.rowcount != 1:
                raise BatchConflict('worker lease expired, lost, or mismatched')

    def release_worker_lease(self, worker, lease_token):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                'DELETE FROM worker_leases WHERE singleton=1 AND worker=? AND lease_token=? AND attempt_id IS NULL',
                (worker, lease_token),
            )

    def reconcile_interrupted(self, *, force_startup=False, now=None, reason='worker interrupted before completion'):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('nonempty interruption reason required')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = time.time() if now is None else float(now() if callable(now) else now)
            now_iso = _utc_iso(current)
            lease = conn.execute(
                'SELECT worker, lease_token, lease_expires_at FROM worker_leases WHERE singleton=1'
            ).fetchone()
            if lease is not None and not force_startup and lease[2] > now_iso:
                raise BatchConflict('cannot reconcile while worker lease is active')
            stale_attempts = conn.execute(
                "SELECT id, batch_id, report_id FROM attempts WHERE status='processing' ORDER BY rowid"
            ).fetchall()
            interrupted_ids = []
            for attempt_id, batch_id, report_id in stale_attempts:
                conn.execute(
                    "UPDATE attempts SET status='interrupted', error=?, finished_at=? WHERE id=?",
                    (reason, now_iso, attempt_id),
                )
                conn.execute(
                    "UPDATE batch_items SET status='queued', worker=NULL WHERE batch_id=? AND report_id=? AND status='processing'",
                    (batch_id, report_id),
                )
                interrupted_ids.append(attempt_id)
            legacy_items = conn.execute(
                "SELECT batch_id, report_id FROM batch_items WHERE status='processing'"
            ).fetchall()
            for batch_id, report_id in legacy_items:
                conn.execute(
                    """UPDATE batch_items SET status='queued', worker=CASE WHEN EXISTS
                       (SELECT 1 FROM attempts a WHERE a.batch_id=batch_items.batch_id
                        AND a.report_id=batch_items.report_id) THEN 'retry' ELSE NULL END
                       WHERE batch_id=? AND report_id=? AND status='processing'""",
                    (batch_id, report_id),
                )
            conn.execute('DELETE FROM worker_leases WHERE singleton=1')
        return {'interrupted_attempts': interrupted_ids, 'released_items': legacy_items}

    def claim_next_attempt(self, batch_id, worker, lease_token, provenance_builder, *, ttl_seconds=30.0, now=None):
        if not callable(provenance_builder):
            raise ValueError('provenance_builder must be callable')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = time.time() if now is None else float(now() if callable(now) else now)
            now_iso = _utc_iso(current)
            expires_iso = _utc_iso(current + ttl_seconds)
            lease = conn.execute(
                'SELECT worker, attempt_id, lease_expires_at, lease_token FROM worker_leases WHERE singleton=1'
            ).fetchone()
            if lease is None or lease[0] != worker or lease[2] <= now_iso or lease[3] != lease_token or lease[1] is not None:
                raise BatchConflict('valid active worker lease required')
            if conn.execute("SELECT 1 FROM batch_items WHERE status='processing'").fetchone():
                raise BatchConflict('another item is processing')
            row = conn.execute(
                """SELECT i.report_id
                   FROM batch_items i
                   JOIN batches b ON b.id=i.batch_id
                   WHERE i.batch_id=? AND b.active=1 AND i.status='queued'
                     AND (
                         (i.worker IS NULL AND NOT EXISTS (
                             SELECT 1 FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id
                         ))
                         OR i.worker='retry'
                     )
                   ORDER BY i.report_id LIMIT 1""",
                (batch_id,),
            ).fetchone()
            if row is None:
                return None
            report_id = row[0]
            record = provenance_builder(batch_id, report_id)
            if not isinstance(record, AttemptProvenance) or record.batch_id != batch_id or record.report_id != report_id:
                raise ValueError('provenance_builder returned mismatched AttemptProvenance')
            conn.execute(
                "INSERT INTO attempts(id,batch_id,report_id,status,worker,started_at) VALUES (?,?,?,'processing',?,?)",
                (record.attempt_id, record.batch_id, record.report_id, worker, now_iso),
            )
            conn.execute(
                "INSERT INTO attempt_provenance(report_id,batch_id,attempt_id,model_id,weights_id,config_id,dataset_id,sampling_policy) VALUES (?,?,?,?,?,?,?,?)",
                tuple(vars(record).values()),
            )
            conn.execute(
                "UPDATE batch_items SET status='processing', worker=? WHERE batch_id=? AND report_id=?",
                (worker, record.batch_id, record.report_id),
            )
            conn.execute(
                "UPDATE worker_leases SET attempt_id=?, heartbeat_at=?, lease_expires_at=? WHERE singleton=1 AND worker=? AND lease_token=?",
                (record.attempt_id, now_iso, expires_iso, worker, lease_token),
            )
            return record

    @staticmethod
    def _coverage_dict(row):
        if row is None:
            return None
        return {
            'source_frames': row[0],
            'samples': row[1],
            'missed_bins': row[2],
            'last_source_timestamp_ms': row[3],
            'last_sample_timestamp_ms': row[4],
            'format_duration_seconds': row[5],
            'terminal_gap_seconds': row[6],
            'interval_seconds': row[7],
            'coverage_complete': bool(row[8]),
            'source_frames_is_lower_bound': None if row[9] is None else bool(row[9]),
        }

    def _review_history_for_report(self, conn, report_id):
        rows = conn.execute(
            """SELECT id, attempt_id, disposition, reviewer, reviewed_at, note
               FROM reviews
               WHERE report_id=?
               ORDER BY rowid ASC""",
            (report_id,),
        ).fetchall()
        history = []
        for rev_id, att_id, disposition, reviewer, reviewed_at, note in rows:
            judgments = dict(
                conn.execute(
                    """SELECT detection_id, judgment
                       FROM review_detection_judgments
                       WHERE review_id=?
                       ORDER BY detection_id ASC""",
                    (rev_id,),
                ).fetchall()
            )
            history.append({
                'review_id': rev_id,
                'attempt_id': att_id,
                'disposition': disposition,
                'reviewer': reviewer,
                'reviewed_at': reviewed_at,
                'note': note,
                'detection_judgments': judgments,
            })
        return history

    def submit_review(self, report_id, attempt_id, disposition, *, reviewer,
                      note=None, detection_judgments=None, expected_review_id=_UNSET, now=None):
        if disposition not in ('confirmed', 'no_confirmed_finding', 'needs_further_inspection'):
            raise ValueError('invalid review disposition')
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError('attempt_id required')
        if (expected_review_id is _UNSET or not isinstance(expected_review_id, str)
                or not expected_review_id.strip()):
            raise ValueError('expected_review_id is required')
        if len(expected_review_id) > 128:
            raise ValueError('expected_review_id exceeds 128 characters')
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError('reviewer required')
        reviewer_clean = reviewer.strip()
        if len(reviewer_clean) > 120:
            raise ValueError('reviewer exceeds 120 characters')
        if note is not None:
            if not isinstance(note, str):
                raise ValueError('note must be text')
            note = note.strip() or None
            if note is not None and len(note) > 2000:
                raise ValueError('note exceeds 2000 characters')
        judgments = {}
        if detection_judgments is not None:
            if not isinstance(detection_judgments, dict):
                raise ValueError('detection_judgments must be a mapping')
            for det_id, verdict in detection_judgments.items():
                if not isinstance(det_id, str) or not det_id.strip():
                    raise ValueError('invalid detection_id in detection_judgments')
                if verdict not in ('confirmed', 'false_positive'):
                    raise ValueError('invalid detection judgment verdict')
                judgments[det_id] = verdict
        if disposition == 'no_confirmed_finding' and any(v == 'confirmed' for v in judgments.values()):
            raise ValueError('no_confirmed_finding cannot include confirmed detection judgments')

        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM reports WHERE id=?', (report_id,)).fetchone():
                raise ValueError('report not found')
            active_item = conn.execute(
                """SELECT 1
                   FROM batch_items i
                   JOIN batches b ON b.id=i.batch_id
                   WHERE i.report_id=? AND b.active=1
                     AND (i.status='processing' OR i.worker='retry')
                   LIMIT 1""",
                (report_id,),
            ).fetchone()
            if active_item:
                raise BatchConflict('review blocked while processing or retry is active')
            current_row = conn.execute(
                """SELECT c.attempt_id
                   FROM current_results c
                   JOIN attempts a ON a.id=c.attempt_id AND a.report_id=c.report_id
                   WHERE c.report_id=? AND a.status='succeeded'""",
                (report_id,),
            ).fetchone()
            if current_row is None:
                raise BatchConflict('no succeeded current result available for review')
            if current_row[0] != attempt_id:
                raise BatchConflict('only the current succeeded attempt can be reviewed')

            if judgments:
                valid_dets = {
                    row[0]
                    for row in conn.execute('SELECT id FROM detections WHERE attempt_id=?', (attempt_id,)).fetchall()
                }
                if any(det_id not in valid_dets for det_id in judgments):
                    raise ValueError('detection does not belong to target attempt')

            latest = conn.execute(
                'SELECT id, disposition FROM reviews WHERE report_id=? ORDER BY rowid DESC LIMIT 1',
                (report_id,),
            ).fetchone()
            if expected_review_id == NO_REVIEW_TOKEN:
                if latest is not None:
                    raise BatchConflict('review was concurrently updated; reload before saving')
            elif latest is None or latest[0] != expected_review_id:
                raise BatchConflict('stale review revision; reload before saving')

            current_state = latest[1] if latest is not None else 'not_reviewed'
            transition('review', current_state, disposition)

            review_id = secrets.token_hex(16)
            reviewed_at = _utc_iso(now() if callable(now) else now)
            for det_id, verdict in sorted(judgments.items()):
                conn.execute(
                    'INSERT INTO review_detection_judgments(review_id, attempt_id, detection_id, judgment) VALUES (?, ?, ?, ?)',
                    (review_id, attempt_id, det_id, verdict),
                )
            conn.execute(
                """INSERT INTO reviews(id, report_id, attempt_id, disposition, reviewer, reviewed_at, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (review_id, report_id, attempt_id, disposition, reviewer_clean, reviewed_at, note),
            )
        return {
            'review_id': review_id,
            'report_id': report_id,
            'attempt_id': attempt_id,
            'disposition': disposition,
            'reviewer': reviewer_clean,
            'reviewed_at': reviewed_at,
            'note': note,
            'detection_judgments': dict(sorted(judgments.items())),
        }

    def list_reports(self):
        with self.connect() as conn:
            conn.execute('BEGIN')
            rows = conn.execute(
                """SELECT r.id, r.road_location, r.observed_date, r.received_at,
                          r.selection, r.rejection_reason, COALESCE(c.consent, 0),
                          (SELECT b.id FROM batch_items i JOIN batches b ON b.id=i.batch_id
                           WHERE i.report_id=r.id AND b.active=1 LIMIT 1),
                          (SELECT a.id FROM attempts a WHERE a.report_id=r.id ORDER BY a.rowid DESC LIMIT 1),
                          (SELECT a.status FROM attempts a WHERE a.report_id=r.id ORDER BY a.rowid DESC LIMIT 1),
                          (SELECT a.error FROM attempts a WHERE a.report_id=r.id ORDER BY a.rowid DESC LIMIT 1),
                          (SELECT cr.attempt_id FROM current_results cr
                           JOIN attempts ca ON ca.id=cr.attempt_id AND ca.report_id=cr.report_id
                           WHERE cr.report_id=r.id AND ca.status='succeeded'),
                          (SELECT rv.id FROM reviews rv JOIN current_results cr ON cr.report_id=rv.report_id AND cr.attempt_id=rv.attempt_id JOIN attempts ca ON ca.id=cr.attempt_id AND ca.report_id=cr.report_id AND ca.status='succeeded' WHERE rv.report_id=r.id ORDER BY rv.rowid DESC LIMIT 1),
                          (SELECT rv.disposition FROM reviews rv JOIN current_results cr ON cr.report_id=rv.report_id AND cr.attempt_id=rv.attempt_id JOIN attempts ca ON ca.id=cr.attempt_id AND ca.report_id=cr.report_id AND ca.status='succeeded' WHERE rv.report_id=r.id ORDER BY rv.rowid DESC LIMIT 1),
                          (SELECT rv.reviewed_at FROM reviews rv JOIN current_results cr ON cr.report_id=rv.report_id AND cr.attempt_id=rv.attempt_id JOIN attempts ca ON ca.id=cr.attempt_id AND ca.report_id=cr.report_id AND ca.status='succeeded' WHERE rv.report_id=r.id ORDER BY rv.rowid DESC LIMIT 1),
                          (SELECT CASE
                               WHEN i.worker='retry' THEN 'queued'
                               WHEN i.status='processing' THEN 'processing'
                               WHEN i.status='queued' AND NOT EXISTS (
                                   SELECT 1 FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id
                               ) THEN 'queued'
                               ELSE NULL
                           END
                           FROM batch_items i JOIN batches b ON b.id=i.batch_id
                           WHERE i.report_id=r.id AND b.active=1 LIMIT 1)
                   FROM reports r
                   LEFT JOIN report_consents c ON c.report_id=r.id
                   ORDER BY r.received_at DESC, r.rowid DESC"""
            ).fetchall()
            items = []
            for row in rows:
                current_attempt_id = row[11]
                det_count = 0
                if current_attempt_id is not None:
                    det_count = conn.execute(
                        'SELECT count(*) FROM detections WHERE attempt_id=?',
                        (current_attempt_id,),
                    ).fetchone()[0]
                effective_proc = row[15] or row[9] or 'not_started'
                items.append({
                    'id': row[0],
                    'road_location': row[1],
                    'observed_date': row[2],
                    'received_at': row[3],
                    'selection': row[4],
                    'rejection_reason': row[5],
                    'consent': bool(row[6]),
                    'active_batch_id': row[7],
                    'latest_attempt_id': row[8],
                    'latest_attempt_status': row[9],
                    'latest_attempt_error': row[10],
                    'effective_processing_status': effective_proc,
                    'current_attempt_id': current_attempt_id,
                    'current_detection_count': det_count,
                    'review_id': row[12],
                    'review_disposition': row[13] or 'not_reviewed',
                    'reviewed_at': row[14],
                })
        return items

    def list_batches(self):
        with self.connect() as conn:
            conn.execute('BEGIN')
            batch_ids = [row[0] for row in conn.execute('SELECT id FROM batches ORDER BY rowid DESC').fetchall()]
            active_row = conn.execute('SELECT id FROM batches WHERE active=1').fetchone()
            active_id = active_row[0] if active_row else None
            return {
                'active_batch_id': active_id,
                'batches': [self._get_batch_status(conn, bid) for bid in batch_ids],
            }

    def get_counters(self):
        with self.connect() as conn:
            conn.execute('BEGIN')
            sel_counts = {'pending': 0, 'selected': 0, 'rejected': 0}
            for sel, cnt in conn.execute('SELECT selection, count(*) FROM reports GROUP BY selection').fetchall():
                if sel in sel_counts:
                    sel_counts[sel] = cnt
            total_reports = sum(sel_counts.values())

            proc = {
                'not_started': 0, 'queued': 0, 'processing': 0,
                'succeeded_reports': 0, 'failed_reports': 0, 'interrupted_reports': 0,
            }
            report_ids = [r[0] for r in conn.execute('SELECT id FROM reports').fetchall()]
            for rid in report_ids:
                active = conn.execute(
                    """SELECT i.status, i.worker, EXISTS(
                           SELECT 1 FROM attempts a WHERE a.batch_id=i.batch_id AND a.report_id=i.report_id
                       )
                       FROM batch_items i JOIN batches b ON b.id=i.batch_id
                       WHERE i.report_id=? AND b.active=1 LIMIT 1""",
                    (rid,),
                ).fetchone()
                if active is not None:
                    i_status, i_worker, has_attempt = active
                    if i_worker == 'retry' or (i_status == 'queued' and not has_attempt):
                        proc['queued'] += 1
                        continue
                    if i_status == 'processing':
                        proc['processing'] += 1
                        continue
                latest = conn.execute(
                    'SELECT status FROM attempts WHERE report_id=? ORDER BY rowid DESC LIMIT 1',
                    (rid,),
                ).fetchone()
                if latest is None:
                    proc['not_started'] += 1
                elif latest[0] == 'succeeded':
                    proc['succeeded_reports'] += 1
                elif latest[0] == 'failed':
                    proc['failed_reports'] += 1
                elif latest[0] == 'interrupted':
                    proc['interrupted_reports'] += 1
                else:
                    proc[latest[0]] += 1

            attempts_counts = {'total': 0, 'succeeded': 0, 'failed': 0, 'interrupted': 0, 'processing': 0}
            for st, cnt in conn.execute('SELECT status, count(*) FROM attempts GROUP BY status').fetchall():
                attempts_counts['total'] += cnt
                if st in attempts_counts:
                    attempts_counts[st] = cnt

            eligible_rows = conn.execute(
                """SELECT c.report_id, c.attempt_id
                   FROM current_results c
                   JOIN attempts a ON a.id=c.attempt_id AND a.report_id=c.report_id
                   WHERE a.status='succeeded'
                     AND NOT EXISTS (
                         SELECT 1 FROM batch_items i JOIN batches b ON b.id=i.batch_id
                         WHERE i.report_id=c.report_id AND b.active=1
                           AND (i.status='processing' OR i.worker='retry')
                     )"""
            ).fetchall()
            review_counts = {
                'eligible_reports': len(eligible_rows),
                'not_reviewed': 0,
                'confirmed': 0,
                'no_confirmed_finding': 0,
                'needs_further_inspection': 0,
                'total_review_records': conn.execute('SELECT count(*) FROM reviews').fetchone()[0],
            }
            for rid, att_id in eligible_rows:
                rv = conn.execute(
                    'SELECT disposition FROM reviews WHERE report_id=? AND attempt_id=? ORDER BY rowid DESC LIMIT 1',
                    (rid, att_id),
                ).fetchone()
                review_counts[rv[0] if rv is not None else 'not_reviewed'] += 1

            current_rows = conn.execute(
                """SELECT c.report_id, c.attempt_id
                   FROM current_results c
                   JOIN attempts a ON a.id=c.attempt_id AND a.report_id=c.report_id
                   WHERE a.status='succeeded'"""
            ).fetchall()
            box_total = 0
            confirmed_boxes = 0
            fp_boxes = 0
            zero_det_reports = 0
            for rid, att_id in current_rows:
                det_count = conn.execute(
                    'SELECT count(*) FROM detections WHERE attempt_id=?', (att_id,),
                ).fetchone()[0]
                box_total += det_count
                if det_count == 0:
                    zero_det_reports += 1
                rv = conn.execute(
                    'SELECT id FROM reviews WHERE report_id=? AND attempt_id=? ORDER BY rowid DESC LIMIT 1',
                    (rid, att_id),
                ).fetchone()
                if rv is not None:
                    for judgment, cnt in conn.execute(
                        'SELECT judgment, count(*) FROM review_detection_judgments WHERE review_id=? GROUP BY judgment',
                        (rv[0],),
                    ).fetchall():
                        if judgment == 'confirmed':
                            confirmed_boxes += cnt
                        elif judgment == 'false_positive':
                            fp_boxes += cnt
            unmarked_boxes = max(0, box_total - confirmed_boxes - fp_boxes)
        return {
            'reports': {'total': total_reports, **sel_counts},
            'processing': proc,
            'attempts': attempts_counts,
            'review': review_counts,
            'detections': {
                'current_attempt_box_total': box_total,
                'confirmed_box_total': confirmed_boxes,
                'false_positive_box_total': fp_boxes,
                'unmarked_box_total': unmarked_boxes,
                'zero_detection_succeeded_reports': zero_det_reports,
                'note': 'Detection box totals count persisted bounding-box records on current succeeded attempts, not unique physical potholes.',
            },
        }

    def get_report_results(self, report_id):
        with self.connect() as conn:
            conn.execute('BEGIN')
            report = conn.execute(
                """SELECT id, selection, road_location, observed_date, received_at,
                          size_bytes, rejection_reason
                   FROM reports WHERE id=?""",
                (report_id,),
            ).fetchone()
            if report is None:
                return None
            current_row = conn.execute(
                """SELECT c.attempt_id
                   FROM current_results c
                   JOIN attempts a ON a.id=c.attempt_id AND a.report_id=c.report_id
                   WHERE c.report_id=? AND a.status='succeeded'""",
                (report_id,),
            ).fetchone()
            current_attempt_id = current_row[0] if current_row else None
            active_item = conn.execute(
                """SELECT 1 FROM batch_items i JOIN batches b ON b.id=i.batch_id
                   WHERE i.report_id=? AND b.active=1 AND (i.status='processing' OR i.worker='retry')
                   LIMIT 1""",
                (report_id,),
            ).fetchone() is not None
            attempt_rows = conn.execute(
                """SELECT a.id, a.batch_id, a.status, a.started_at, a.finished_at, a.error,
                          p.model_id, p.weights_id, p.config_id, p.dataset_id, p.sampling_policy,
                          cv.source_frames, cv.samples, cv.missed_bins, cv.last_source_timestamp_ms,
                          cv.last_sample_timestamp_ms, cv.format_duration_seconds,
                          cv.terminal_gap_seconds, cv.interval_seconds, cv.coverage_complete,
                          cv.source_frames_is_lower_bound
                   FROM attempts a
                   LEFT JOIN attempt_provenance p ON p.attempt_id=a.id
                   LEFT JOIN attempt_coverage cv ON cv.attempt_id=a.id
                   WHERE a.report_id=?
                   ORDER BY a.rowid ASC""",
                (report_id,),
            ).fetchall()
            attempts = []
            current_result = None
            for row in attempt_rows:
                attempt_id = row[0]
                ev_rows = conn.execute(
                    'SELECT frame_index, timestamp_ms, evidence_ref FROM attempt_evidence WHERE attempt_id=? ORDER BY frame_index ASC',
                    (attempt_id,),
                ).fetchall()
                det_rows = conn.execute(
                    """SELECT d.id, d.frame_index, d.timestamp_ms, d.frame_width, d.frame_height,
                              d.label, d.confidence, d.x1, d.y1, d.x2, d.y2, de.evidence_ref
                       FROM detections d
                       LEFT JOIN detection_evidence de ON de.detection_id=d.id
                       WHERE d.attempt_id=?
                       ORDER BY d.frame_index ASC, d.id ASC""",
                    (attempt_id,),
                ).fetchall()
                item = {
                    'attempt_id': attempt_id,
                    'batch_id': row[1],
                    'status': row[2],
                    'started_at': row[3],
                    'finished_at': row[4],
                    'error': row[5],
                    'provenance': None if row[6] is None else {
                        'model_id': row[6], 'weights_id': row[7], 'config_id': row[8],
                        'dataset_id': row[9], 'sampling_policy': row[10],
                    },
                    'coverage': self._coverage_dict(row[11:]) if row[11] is not None else None,
                    'evidence_frames': [
                        {'frame_index': r[0], 'timestamp_ms': r[1], 'evidence_ref': r[2]}
                        for r in ev_rows
                    ],
                    'detections': [
                        {
                            'id': d[0], 'frame_index': d[1], 'timestamp_ms': d[2],
                            'frame_width': d[3], 'frame_height': d[4], 'label': d[5],
                            'confidence': d[6], 'box': [d[7], d[8], d[9], d[10]],
                            'evidence_ref': d[11],
                        }
                        for d in det_rows
                    ],
                }
                attempts.append(item)
                if attempt_id == current_attempt_id:
                    current_result = item
            review_history = self._review_history_for_report(conn, report_id)
            review_eligible = bool(current_attempt_id is not None and not active_item)
            review_block_reason = None
            if not review_eligible:
                review_block_reason = (
                    'retry or processing in progress' if active_item
                    else 'no succeeded result available'
                )
            return {
                'report_id': report[0],
                'selection': report[1],
                'road_location': report[2],
                'observed_date': report[3],
                'received_at': report[4],
                'size_bytes': report[5],
                'rejection_reason': report[6],
                'review_eligible': review_eligible,
                'review_block_reason': review_block_reason,
                'current_review': next((review for review in reversed(review_history)
                                        if review['attempt_id'] == current_attempt_id), None),
                'expected_review_id': review_history[-1]['review_id'] if review_history else NO_REVIEW_TOKEN,
                'review_history': review_history,
                'current_result': current_result,
                'attempts': attempts,
            }

    def is_evidence_authorized_for_report(self, report_id, evidence_ref):
        return self.authorized_report_evidence_attempt(report_id, evidence_ref) is not None

    def authorized_report_evidence_attempt(self, report_id, evidence_ref):
        if not _valid_ref(evidence_ref):
            return None
        with self.connect() as conn:
            row = conn.execute(
                """SELECT a.id
                   FROM current_results c
                   JOIN attempts a ON a.id=c.attempt_id AND a.report_id=c.report_id
                   WHERE c.report_id=? AND a.status='succeeded'
                     AND (
                         EXISTS (
                             SELECT 1 FROM detections d
                             JOIN detection_evidence de ON de.detection_id=d.id
                             WHERE d.attempt_id=a.id AND de.evidence_ref=?
                         )
                         OR EXISTS (
                             SELECT 1 FROM attempt_evidence ae
                             WHERE ae.attempt_id=a.id AND ae.evidence_ref=?
                         )
                     )""",
                (report_id, evidence_ref, evidence_ref),
            ).fetchone()
        return row[0] if row else None

    def is_evidence_authorized_for_attempt(self, attempt_id, evidence_ref):
        if not _valid_ref(evidence_ref):
            return False
        with self.connect() as conn:
            row = conn.execute(
                """SELECT 1
                   FROM attempts a
                   WHERE a.id=?
                     AND (
                         EXISTS (
                             SELECT 1 FROM detections d
                             JOIN detection_evidence de ON de.detection_id=d.id
                             WHERE d.attempt_id=a.id AND de.evidence_ref=?
                         )
                         OR EXISTS (
                             SELECT 1 FROM attempt_evidence ae
                             WHERE ae.attempt_id=a.id AND ae.evidence_ref=?
                         )
                     )""",
                (attempt_id, evidence_ref, evidence_ref),
            ).fetchone()
        return row is not None
