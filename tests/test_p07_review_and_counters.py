import sqlite3
import subprocess

import pytest

from app.batch_store import BatchConflict, BatchStore
from app.contracts import AttemptProvenance, Detection, Frame, NO_REVIEW_TOKEN
from app.storage_quota import StorageRuntime
from app.video_evidence import process_attempt_video
from app.video_processing import TimeSamplingReport, VideoLimits


def _h264_clip(path):
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
         'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
         '-threads', '1', '-pix_fmt', 'yuv420p', str(path)],
        check=True, timeout=15,
    )
    return path


def _insert_report(store, report_id, key, *, road='Jalan Merdeka', observed='2026-11-30'):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, video_storage_key, size_bytes, created_at) "
            "VALUES (?, ?, ?, '2026-11-30T00:00:00Z', ?, 1200, '2026-11-30T00:00:00Z')",
            (report_id, road, observed, key),
        )
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def _seed_succeeded_attempt(store, runtime, report_id, batch_id, attempt_id, boxes=()):
    key = 'b' * 64
    _insert_report(store, report_id, key)
    store.select(report_id)
    store.start_batch(batch_id)
    store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=60.0, now=1000.0)
    prov = AttemptProvenance(report_id, batch_id, attempt_id, 'sim-m', 'sim-w', 'cfg-1', 'none', 'time-2.0s')
    store.claim_next_attempt(batch_id, 'w1', 'tok-1', lambda _b, _r: prov, ttl_seconds=60.0, now=1000.0)
    ref = runtime.evidence.save(b'P6\n32 24\n255\n' + b'\x00' * (32 * 24 * 3))
    frame = Frame(32, 24, 0, 0.0)
    entries = []
    for idx, box in enumerate(boxes):
        det = Detection(frame, 'pothole', 0.85, box)
        entries.append((f'{attempt_id}:0:{idx}', det, ref))
    cov = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)
    store.publish_verified_attempt(
        attempt_id, 'w1', entries,
        coverage=cov, frame_evidence=[(0, 0.0, ref)],
        evidence_store=runtime.evidence, lease_token='tok-1', now=1000.0,
    )
    store.release_worker_lease('w1', 'tok-1')
    store.close_batch(batch_id)
    return ref


def test_v7_to_v8_upgrade_preserves_existing_reviews_and_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / 'v7.sqlite'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            CREATE TABLE reports (id TEXT PRIMARY KEY, selection TEXT NOT NULL DEFAULT 'pending');
            CREATE TABLE batches (id TEXT PRIMARY KEY, active INTEGER NOT NULL);
            CREATE TABLE batch_items (batch_id TEXT NOT NULL, report_id TEXT NOT NULL, status TEXT NOT NULL, worker TEXT, PRIMARY KEY(batch_id, report_id));
            CREATE TABLE attempts (id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, report_id TEXT NOT NULL, status TEXT NOT NULL, worker TEXT, started_at TEXT, finished_at TEXT, error TEXT, UNIQUE(id, report_id));
            CREATE TABLE attempt_coverage (attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), source_frames INTEGER NOT NULL, samples INTEGER NOT NULL, missed_bins INTEGER NOT NULL, last_source_timestamp_ms REAL, last_sample_timestamp_ms REAL, format_duration_seconds REAL, terminal_gap_seconds REAL, interval_seconds REAL NOT NULL, coverage_complete INTEGER NOT NULL);
            CREATE TABLE detections (id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id));
            CREATE TABLE reviews (
                id TEXT PRIMARY KEY NOT NULL,
                report_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL,
                disposition TEXT NOT NULL CHECK(disposition IN ('confirmed', 'no_confirmed_finding', 'needs_further_inspection')),
                reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, note TEXT,
                FOREIGN KEY(attempt_id, report_id) REFERENCES attempts(id, report_id)
            );
            INSERT INTO reports VALUES ('r1', 'selected');
            INSERT INTO batches VALUES ('b1', 0);
            INSERT INTO batch_items VALUES ('b1', 'r1', 'queued', NULL);
            INSERT INTO attempts VALUES ('a1', 'b1', 'r1', 'succeeded', 'w1', '2026-11-30T00:00:00Z', '2026-11-30T00:01:00Z', NULL);
            INSERT INTO reviews VALUES ('rev-old', 'r1', 'a1', 'confirmed', 'admin', '2026-11-30T00:02:00Z', 'existing note');
            PRAGMA user_version = 7;
        ''')

    def fail_v8(conn):
        conn.execute('CREATE TABLE transient_v8 (id TEXT)')
        raise RuntimeError('v8 upgrade failed')

    monkeypatch.setattr(BatchStore, '_upgrade_review_history', staticmethod(fail_v8))
    with pytest.raises(RuntimeError, match='v8 upgrade failed'):
        BatchStore(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (7,)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='transient_v8'").fetchall() == []
        assert conn.execute('SELECT id, disposition, note FROM reviews').fetchall() == [('rev-old', 'confirmed', 'existing note')]

    monkeypatch.undo()
    store = BatchStore(path)
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (11,)
        assert conn.execute('SELECT id, disposition, note FROM reviews').fetchall() == [('rev-old', 'confirmed', 'existing note')]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert 'review_detection_judgments' in tables
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            conn.execute("UPDATE reviews SET note='tampered' WHERE id='rev-old'")
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            conn.execute("DELETE FROM reviews WHERE id='rev-old'")


def test_reject_report_requires_reason_and_respects_active_or_succeeded_locks(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _insert_report(store, 'r1', 'a' * 64)
        with pytest.raises(ValueError, match='reason'):
            store.reject('r1', '   ')
        store.reject('r1', 'Video buram dan di luar ruas jalan')
        assert store.get_report('r1')['selection'] == 'rejected'
        assert store.get_report('r1')['rejection_reason'] == 'Video buram dan di luar ruas jalan'
        with pytest.raises(ValueError):
            store.select('r1')

        _seed_succeeded_attempt(store, runtime, 'r2', 'b1', 'a1')
        with pytest.raises((BatchConflict, ValueError)):
            store.reject('r2', 'late reject')
        with pytest.raises(BatchConflict, match='succeeded'):
            store.deselect('r2')


def test_review_guards_mixed_findings_history_and_optimistic_concurrency(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        # Mixed findings on succeeded attempt: 2 boxes (1 true pothole, 1 shadow false positive).
        _seed_succeeded_attempt(store, runtime, 'r1', 'b1', 'a1', boxes=[(1, 1, 10, 10), (12, 2, 24, 18)])

        # Unprocessed / failed / interrupted attempts cannot be reviewed.
        _insert_report(store, 'r_fail', 'a' * 64)
        store.select('r_fail')
        store.start_batch('b0')
        store.acquire_worker_lease('w1', 'tok-0', ttl_seconds=60.0, now=1000.0)
        prov0 = AttemptProvenance('r_fail', 'b0', 'a_fail', 'm', 'w', 'c', 'd', 'time-2.0s')
        store.claim_next_attempt('b0', 'w1', 'tok-0', lambda _b, _r: prov0, ttl_seconds=60.0, now=1000.0)
        store.fail_attempt_with_evidence('a_fail', 'w1', 'failed', 'decode failed', lease_token='tok-0', now=1000.0)
        store.release_worker_lease('w1', 'tok-0')
        store.close_batch('b0')

        with pytest.raises(BatchConflict, match='succeeded'):
            store.submit_review('r_fail', 'a_fail', 'no_confirmed_finding', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
        assert store.get_report_results('r_fail')['review_eligible'] is False
        store.deselect('r_fail')

        # Interrupted attempts cannot be reviewed either.
        _insert_report(store, 'r_int', 'c' * 64)
        store.select('r_int')
        store.start_batch('b_int')
        store.acquire_worker_lease('w1', 'tok-int', ttl_seconds=60.0, now=1000.0)
        prov_int = AttemptProvenance('r_int', 'b_int', 'a_int', 'm', 'w', 'c', 'd', 'time-2.0s')
        store.claim_next_attempt('b_int', 'w1', 'tok-int', lambda _b, _r: prov_int, ttl_seconds=60.0, now=1000.0)
        store.fail_attempt_with_evidence('a_int', 'w1', 'interrupted', 'shutdown', lease_token='tok-int', now=1000.0)
        store.release_worker_lease('w1', 'tok-int')
        store.close_batch('b_int')
        with pytest.raises(BatchConflict, match='succeeded'):
            store.submit_review('r_int', 'a_int', 'no_confirmed_finding', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
        assert store.get_report_results('r_int')['review_eligible'] is False

        res = store.get_report_results('r1')
        assert res['review_eligible'] is True
        assert res['current_review'] is None
        assert res['expected_review_id'] == NO_REVIEW_TOKEN
        d0, d1 = [d['id'] for d in res['current_result']['detections']]

        # Omitted, null, empty, and whitespace expected_review_id rejected as ValueError.
        with pytest.raises(ValueError, match='expected_review_id'):
            store.submit_review('r1', 'a1', 'confirmed', reviewer='admin')
        for bad_token in (None, '', '   '):
            with pytest.raises(ValueError, match='expected_review_id'):
                store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', expected_review_id=bad_token)

        # Stale expected_review_id rejected before first review.
        with pytest.raises(BatchConflict):
            store.submit_review('r1', 'a1', 'confirmed', reviewer='admin', expected_review_id='stale')

        # Cross-attempt / unknown detection ID rejected.
        with pytest.raises(ValueError, match='detection'):
            store.submit_review('r1', 'a1', 'confirmed', reviewer='admin',
                                detection_judgments={'unknown-det': 'confirmed'},
                                expected_review_id=NO_REVIEW_TOKEN)

        # Initial review with mixed judgments and explicit NO_REVIEW_TOKEN.
        rev1 = store.submit_review(
            'r1', 'a1', 'confirmed',
            reviewer='admin',
            note='Kotak 0 benar lubang, kotak 1 bayangan pohon.',
            detection_judgments={d0: 'confirmed', d1: 'false_positive'},
            expected_review_id=NO_REVIEW_TOKEN,
            now=1010.0,
        )
        assert rev1['disposition'] == 'confirmed'
        assert rev1['detection_judgments'] == {d0: 'confirmed', d1: 'false_positive'}

        # Concurrent stale edit using old NO_REVIEW_TOKEN fails cleanly.
        with pytest.raises(BatchConflict, match='review'):
            store.submit_review(
                'r1', 'a1', 'needs_further_inspection',
                reviewer='admin',
                expected_review_id=NO_REVIEW_TOKEN,
                now=1015.0,
            )

        # Valid edit appends a second review record while keeping rev1 intact in history.
        rev2 = store.submit_review(
            'r1', 'a1', 'needs_further_inspection',
            reviewer='admin',
            note='Perlu survei ulang karena genangan air.',
            detection_judgments={d0: 'confirmed', d1: 'false_positive'},
            expected_review_id=rev1['review_id'],
            now=1020.0,
        )
        assert rev2['review_id'] != rev1['review_id']
        after = store.get_report_results('r1')
        assert after['current_review']['review_id'] == rev2['review_id']
        assert after['current_review']['disposition'] == 'needs_further_inspection'
        assert [r['disposition'] for r in after['review_history']] == ['confirmed', 'needs_further_inspection']
        # Raw detections in attempt remain unchanged by human review.
        assert len(after['current_result']['detections']) == 2


def test_review_blocked_on_old_attempt_and_during_active_retry(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _insert_report(store, 'r1', 'a' * 64)
        store.select('r1')
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=60.0, now=1000.0)
        # First attempt fails; second attempt succeeds.
        p1 = AttemptProvenance('r1', 'b1', 'a1-old', 'm', 'w', 'c', 'd', 'time-2.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: p1, ttl_seconds=60.0, now=1000.0)
        store.fail_attempt_with_evidence('a1-old', 'w1', 'failed', 'timeout', lease_token='tok-1', now=1001.0)
        store.retry_attempt('a1-old')
        # Active retry queued -> review must be blocked while retry is pending/processing.
        with pytest.raises(BatchConflict):
            store.submit_review('r1', 'a1-old', 'no_confirmed_finding', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
        assert store.get_report_results('r1')['review_eligible'] is False

        p2 = AttemptProvenance('r1', 'b1', 'a2-new', 'm', 'w', 'c', 'd', 'time-2.0s')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: p2, ttl_seconds=60.0, now=1002.0)
        ref = runtime.evidence.save(b'P6\n32 24\n255\n' + b'\x00' * (32 * 24 * 3))
        cov = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)
        store.publish_verified_attempt('a2-new', 'w1', [], coverage=cov, frame_evidence=[(0, 0.0, ref)],
                                       evidence_store=runtime.evidence, lease_token='tok-1', now=1003.0)
        store.release_worker_lease('w1', 'tok-1')
        store.close_batch('b1')

        # Old failed attempt ID cannot be reviewed even after a2-new succeeds.
        with pytest.raises(BatchConflict, match='current'):
            store.submit_review('r1', 'a1-old', 'no_confirmed_finding', reviewer='admin', expected_review_id=NO_REVIEW_TOKEN)
        # Zero-detection succeeded attempt can be reviewed as no_confirmed_finding.
        rev = store.submit_review('r1', 'a2-new', 'no_confirmed_finding',
                                  reviewer='admin', note='Tidak ditemukan lubang pada frame sampel.',
                                  expected_review_id=NO_REVIEW_TOKEN)
        assert rev['disposition'] == 'no_confirmed_finding'


def test_counters_do_not_attribute_old_attempt_review_to_current_result(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _seed_succeeded_attempt(store, runtime, 'r1', 'b1', 'a1')
        store.submit_review('r1', 'a1', 'no_confirmed_finding', reviewer='admin',
                            expected_review_id=NO_REVIEW_TOKEN)
        # Model pre-existing historical data with a different current attempt.
        with store.connect() as conn:
            conn.execute('PRAGMA foreign_keys=OFF')
            conn.execute("INSERT INTO attempts (id, batch_id, report_id, status) VALUES ('a2', 'b1', 'r1', 'succeeded')")
            conn.execute("UPDATE current_results SET attempt_id='a2' WHERE report_id='r1'")
        counters = store.get_counters()['review']
        assert counters['not_reviewed'] == 1
        assert counters['no_confirmed_finding'] == 0
        assert counters['total_review_records'] == 1
        listed = next(item for item in store.list_reports() if item['id'] == 'r1')
        assert listed['review_disposition'] == 'not_reviewed'
        assert listed['review_id'] is None
        assert listed['reviewed_at'] is None
        detail = store.get_report_results('r1')
        assert detail['current_review'] is None
        assert len(detail['review_history']) == 1
        assert detail['expected_review_id'] == detail['review_history'][-1]['review_id']


def test_detection_counters_use_current_attempt_review_when_other_attempt_review_is_newer(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        _seed_succeeded_attempt(store, runtime, 'r1', 'b1', 'a1', boxes=((1, 1, 10, 10),))
        detection_id = store.get_report_results('r1')['current_result']['detections'][0]['id']
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin',
                            detection_judgments={detection_id: 'confirmed'},
                            expected_review_id=NO_REVIEW_TOKEN)
        # Synthetic historical data: a later review points to another attempt.
        with store.connect() as conn:
            conn.execute("INSERT INTO attempts(id,batch_id,report_id,status) VALUES ('a2','b1','r1','succeeded')")
            conn.execute("INSERT INTO reviews(id,report_id,attempt_id,disposition,reviewer,reviewed_at) VALUES ('old-other','r1','a2','no_confirmed_finding','admin','2026-12-01')")
        counters = store.get_counters()
        assert counters['review']['confirmed'] == 1
        assert counters['detections']['confirmed_box_total'] == 1
        assert counters['detections']['unmarked_box_total'] == 0
        detail = store.get_report_results('r1')
        assert detail['current_review']['attempt_id'] == 'a1'
        assert detail['current_review']['review_id'] != 'old-other'
        assert detail['expected_review_id'] == 'old-other'
        store.submit_review('r1', 'a1', 'confirmed', reviewer='admin',
                            detection_judgments={detection_id: 'confirmed'},
                            expected_review_id=detail['expected_review_id'])
        assert store.get_report_results('r1')['current_review']['attempt_id'] == 'a1'


def test_counters_across_retries_partial_failure_zero_detections_and_review_edits(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with StorageRuntime(root, max_storage_bytes=1_000_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        # r_pending, r_rejected, r_fail (failed then retried -> succeeded with 2 boxes),
        # r_zero (succeeded with 0 boxes), r_still_failed (failed once, not retried).
        _insert_report(store, 'r_pending', '0' * 64)
        _insert_report(store, 'r_rejected', '1' * 64)
        store.reject('r_rejected', 'Duplikat laporan')

        _insert_report(store, 'r_retried', '2' * 64)
        _insert_report(store, 'r_zero', '3' * 64)
        _insert_report(store, 'r_failed', '4' * 64)
        for rid in ('r_retried', 'r_zero', 'r_failed'):
            store.select(rid)
        store.start_batch('b1')
        store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=60.0, now=1000.0)

        # r_failed fails cleanly
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda b, r: AttemptProvenance(r, b, f'a-{r}-1', 'm', 'w', 'c', 'd', 'p'), ttl_seconds=60.0, now=1000.0)
        store.fail_attempt_with_evidence('a-r_failed-1', 'w1', 'failed', 'corrupt video', lease_token='tok-1', now=1001.0)

        # r_retried fails first, then retries and succeeds with 2 boxes
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda b, r: AttemptProvenance(r, b, 'a-r_retried-1', 'm', 'w', 'c', 'd', 'p'), ttl_seconds=60.0, now=1002.0)
        store.fail_attempt_with_evidence('a-r_retried-1', 'w1', 'failed', 'transient error', lease_token='tok-1', now=1003.0)

        # r_zero succeeds with 0 boxes
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda b, r: AttemptProvenance(r, b, 'a-r_zero-1', 'm', 'w', 'c', 'd', 'p'), ttl_seconds=60.0, now=1004.0)
        ref_z = runtime.evidence.save(b'P6\n32 24\n255\n' + b'\x00' * (32 * 24 * 3))
        cov = TimeSamplingReport(4, 1, 0, 1500.0, 0.0, 2.0, 1.5, 2.0)
        store.publish_verified_attempt('a-r_zero-1', 'w1', [], coverage=cov, frame_evidence=[(0, 0.0, ref_z)],
                                       evidence_store=runtime.evidence, lease_token='tok-1', now=1005.0)

        # Retry r_retried -> a-r_retried-2 succeeds with 2 boxes
        store.retry_attempt('a-r_retried-1')
        store.claim_next_attempt('b1', 'w1', 'tok-1', lambda b, r: AttemptProvenance(r, b, 'a-r_retried-2', 'm', 'w', 'c', 'd', 'p'), ttl_seconds=60.0, now=1006.0)
        ref_r = runtime.evidence.save(b'P6\n32 24\n255\n' + b'\x00' * (32 * 24 * 3))
        frame = Frame(32, 24, 0, 0.0)
        d_a = Detection(frame, 'pothole', 0.9, (1, 1, 8, 8))
        d_b = Detection(frame, 'pothole', 0.6, (10, 10, 20, 20))
        store.publish_verified_attempt(
            'a-r_retried-2', 'w1', [('det-a', d_a, ref_r), ('det-b', d_b, ref_r)],
            coverage=cov, frame_evidence=[(0, 0.0, ref_r)],
            evidence_store=runtime.evidence, lease_token='tok-1', now=1007.0,
        )
        store.release_worker_lease('w1', 'tok-1')

        # Review r_retried twice (edit) + review r_zero as no_confirmed_finding
        r1_rev1 = store.submit_review(
            'r_retried', 'a-r_retried-2', 'needs_further_inspection',
            reviewer='admin', detection_judgments={'det-a': 'confirmed'},
            expected_review_id=NO_REVIEW_TOKEN, now=1010.0,
        )
        store.submit_review(
            'r_retried', 'a-r_retried-2', 'confirmed',
            reviewer='admin', detection_judgments={'det-a': 'confirmed', 'det-b': 'false_positive'},
            expected_review_id=r1_rev1['review_id'], now=1011.0,
        )
        store.submit_review(
            'r_zero', 'a-r_zero-1', 'no_confirmed_finding',
            reviewer='admin', expected_review_id=NO_REVIEW_TOKEN, now=1012.0,
        )

        counters = store.get_counters()
        assert counters['reports'] == {'total': 5, 'pending': 1, 'selected': 3, 'rejected': 1}
        assert counters['processing'] == {
            'not_started': 2, 'queued': 0, 'processing': 0,
            'succeeded_reports': 2, 'failed_reports': 1, 'interrupted_reports': 0,
        }
        assert counters['attempts'] == {'total': 4, 'succeeded': 2, 'failed': 2, 'interrupted': 0, 'processing': 0}
        assert counters['review'] == {
            'eligible_reports': 2,
            'not_reviewed': 0,
            'confirmed': 1,
            'no_confirmed_finding': 1,
            'needs_further_inspection': 0,
            'total_review_records': 3,
        }
        assert counters['detections'] == {
            'current_attempt_box_total': 2,
            'confirmed_box_total': 1,
            'false_positive_box_total': 1,
            'unmarked_box_total': 0,
            'zero_detection_succeeded_reports': 1,
            'note': 'Detection box totals count persisted bounding-box records on current succeeded attempts, not unique physical potholes.',
        }
