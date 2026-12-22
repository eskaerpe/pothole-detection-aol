"""P06-C1: sealed manifest binding in the publication data model."""

import sqlite3

import pytest

from app.attempt_publication import AttemptBundleWriter, bundle_token
from app.batch_store import BatchStore
from app.contracts import AttemptProvenance, Detection, Frame

def _ppm(index):
    return b'P6\n1 1\n255\n' + bytes((index, 1, 2))


class _Coverage:
    def __init__(self, samples):
        self.source_frames = samples
        self.samples = samples
        self.missed_bins = 0
        self.last_source_timestamp_ms = float(max(samples - 1, 0))
        self.last_sample_timestamp_ms = float(max(samples - 1, 0))
        self.format_duration_seconds = 1.0
        self.terminal_gap_seconds = 0.0
        self.interval_seconds = 1.0

    def coverage_complete(self):
        return True


class _ManifestReader:
    """Stand-in evidence store: reads through the sealed manifest only."""

    def __init__(self, root, attempt_id):
        self.bundle = root / 'bundles' / bundle_token(attempt_id)

    def read(self, ref):
        return (self.bundle / ref).read_bytes()


def _private_root(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def _seed(tmp_path, *, attempt_id='a1', report_id='r1', batch_id='b1'):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, "
            "video_storage_key, size_bytes, created_at) VALUES (?, 'Road B', "
            "'2026-11-30', '2026-11-30T00:00:00Z', 'k', 100, '2026-11-30T00:00:00Z')",
            (report_id,),
        )
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))
    store.select(report_id)
    store.start_batch(batch_id)
    store.claim_attempt(
        AttemptProvenance(report_id, batch_id, attempt_id, 'm', 'w', 'c', 'd', 'policy'), 'w1')
    return store


def _bundle(tmp_path, attempt_id='a1', frames=2):
    writer = AttemptBundleWriter(_private_root(tmp_path), attempt_id, max_bytes=10_000)
    file_ids = [writer.add_frame(_ppm(index), frame_index=index) for index in range(frames)]
    manifest = writer.seal()
    writer.finalize()
    writer.close()
    return manifest, file_ids


def _detections(file_ids):
    return [(f'{index}:0',
             Detection(Frame(8, 8, index, float(index)), 'pothole', 0.8, (1, 1, 4, 4)),
             ref)
            for index, ref in enumerate(file_ids)]


def _frame_evidence(file_ids):
    return [(index, float(index), ref) for index, ref in enumerate(file_ids)]


def test_fresh_schema_is_version_ten_with_manifest_tables(tmp_path):
    store = BatchStore(tmp_path / 'db.sqlite')
    store.initialize()
    store.initialize()
    with store.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'attempt_manifests', 'attempt_manifest_files'} <= tables
        assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_v9_schema_upgrades_additively_and_preserves_rows(tmp_path):
    store = _seed(tmp_path)
    with store.connect() as conn:
        conn.execute('DROP TABLE attempt_manifest_files')
        conn.execute('DROP TABLE attempt_manifests')
        conn.execute('PRAGMA user_version = 9')
    upgraded = BatchStore(tmp_path / 'db.sqlite')
    upgraded.initialize()
    with upgraded.connect() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
        assert conn.execute('SELECT id, status FROM attempts').fetchall() == [('a1', 'processing')]
        assert conn.execute('SELECT count(*) FROM current_results').fetchone() == (0,)
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_manifest_upgrade_failure_rolls_back_version_and_tables(tmp_path, monkeypatch):
    store = _seed(tmp_path)
    with store.connect() as conn:
        conn.execute('DROP TABLE attempt_manifest_files')
        conn.execute('DROP TABLE attempt_manifests')
        conn.execute('PRAGMA user_version = 9')

    def fail(conn):
        conn.execute('CREATE TABLE transient_manifest (id TEXT)')
        raise RuntimeError('manifest upgrade failed')

    monkeypatch.setattr(BatchStore, '_upgrade_publication_manifests', staticmethod(fail))
    with pytest.raises(RuntimeError, match='manifest upgrade failed'):
        BatchStore(tmp_path / 'db.sqlite').initialize()
    with sqlite3.connect(tmp_path / 'db.sqlite') as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (9,)
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE name='transient_manifest'").fetchall() == []


def test_publish_binds_sealed_manifest_atomically(tmp_path):
    store = _seed(tmp_path)
    manifest, file_ids = _bundle(tmp_path)
    store.publish_verified_attempt(
        'a1', 'w1', _detections(file_ids), coverage=_Coverage(2),
        frame_evidence=_frame_evidence(file_ids),
        evidence_store=_ManifestReader(_private_root(tmp_path), 'a1'), manifest=manifest,
    )
    binding = store.get_attempt_manifest('a1')
    assert binding['bundle_id'] == bundle_token('a1')
    assert binding['manifest_digest'] == manifest.digest
    assert binding['manifest_version'] == 1
    assert binding['manifest_bytes'] == len(manifest.to_bytes())
    assert [entry['file_id'] for entry in binding['files']] == file_ids
    assert [entry['frame_index'] for entry in binding['files']] == [0, 1]
    assert all(entry['byte_length'] == len(_ppm(0)) for entry in binding['files'])
    with store.connect() as conn:
        assert conn.execute(
            'SELECT evidence_ref FROM attempt_evidence ORDER BY frame_index').fetchall() == [
                (file_ids[0],), (file_ids[1],)]
        assert conn.execute('SELECT attempt_id FROM current_results').fetchall() == [('a1',)]
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_publish_rejects_cross_attempt_manifest(tmp_path):
    store = _seed(tmp_path)
    manifest, file_ids = _bundle(tmp_path, attempt_id='a-other')
    with pytest.raises(ValueError, match='manifest attempt mismatch'):
        store.publish_verified_attempt(
            'a1', 'w1', _detections(file_ids), coverage=_Coverage(2),
            frame_evidence=_frame_evidence(file_ids),
            evidence_store=_ManifestReader(_private_root(tmp_path), 'a-other'),
            manifest=manifest,
        )
    assert store.get_attempt_manifest('a1') is None
    with store.connect() as conn:
        assert conn.execute('SELECT status FROM attempts').fetchall() == [('processing',)]
        assert conn.execute('SELECT count(*) FROM detections').fetchone() == (0,)


def test_publish_rejects_frame_evidence_missing_from_manifest(tmp_path):
    store = _seed(tmp_path)
    manifest, file_ids = _bundle(tmp_path, frames=2)
    with pytest.raises(ValueError, match='manifest file association'):
        store.publish_verified_attempt(
            'a1', 'w1', _detections(file_ids), coverage=_Coverage(2),
            frame_evidence=_frame_evidence([file_ids[0], file_ids[0]]),
            evidence_store=_ManifestReader(_private_root(tmp_path), 'a1'), manifest=manifest,
        )
    assert store.get_attempt_manifest('a1') is None


def test_publish_rejects_manifest_with_extra_unreferenced_file(tmp_path):
    store = _seed(tmp_path)
    manifest, file_ids = _bundle(tmp_path, frames=3)
    with pytest.raises(ValueError, match='manifest file association'):
        store.publish_verified_attempt(
            'a1', 'w1', _detections(file_ids[:2]), coverage=_Coverage(2),
            frame_evidence=_frame_evidence(file_ids[:2]),
            evidence_store=_ManifestReader(_private_root(tmp_path), 'a1'), manifest=manifest,
        )
    assert store.get_attempt_manifest('a1') is None


def test_committed_manifest_binding_is_immutable(tmp_path):
    store = _seed(tmp_path)
    manifest, file_ids = _bundle(tmp_path)
    store.publish_verified_attempt(
        'a1', 'w1', _detections(file_ids), coverage=_Coverage(2),
        frame_evidence=_frame_evidence(file_ids),
        evidence_store=_ManifestReader(_private_root(tmp_path), 'a1'), manifest=manifest,
    )
    for statement, args in (
        ('UPDATE attempt_manifests SET manifest_digest = ?', ('0' * 64,)),
        ('DELETE FROM attempt_manifests', ()),
        ('UPDATE attempt_manifest_files SET sha256 = ?', ('0' * 64,)),
        ('DELETE FROM attempt_manifest_files', ()),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            with store.connect() as conn:
                conn.execute(statement, args)
    with pytest.raises(sqlite3.IntegrityError):
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO attempt_manifests(attempt_id, manifest_version, bundle_id, "
                "manifest_digest, manifest_bytes, file_count, total_bytes, sealed_at) "
                "VALUES ('a1', 1, ?, ?, 10, 0, 0, '2026-12-01T00:00:00Z')",
                (bundle_token('a1'), '1' * 64),
            )
    assert store.get_attempt_manifest('a1')['manifest_digest'] == manifest.digest


def test_legacy_publication_without_manifest_stays_unbound(tmp_path):
    store = _seed(tmp_path)
    store.publish_verified_attempt(
        'a1', 'w1', _detections([]), coverage=_Coverage(1),
        frame_evidence=[(0, 0.0, 'a' * 64)],
        evidence_store=type('S', (), {'read': staticmethod(lambda ref: _ppm(0))})(),
    )
    assert store.get_attempt_manifest('a1') is None
    with store.connect() as conn:
        assert conn.execute('SELECT status FROM attempts').fetchall() == [('succeeded',)]
