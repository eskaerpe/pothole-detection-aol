from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from app.batch_store import BatchStore
from app.contracts import AttemptProvenance, Detection, Frame, NO_REVIEW_TOKEN
from app.priority_store import (
    PriorityConflict, PriorityNotFound, PriorityStore, normalize_road, score_segment,
)
from app.storage_quota import StorageRuntime
from app.video_processing import TimeSamplingReport
from test_p07_review_and_counters import _insert_report

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, start=NOW):
        self.now = start

    def __call__(self):
        return self.now.timestamp()

    def advance(self, **kw):
        self.now += timedelta(**kw)


def _day(age):
    return (NOW - timedelta(days=age)).date().isoformat()


def _potholes(*groups, oldest):
    return [{'status': s, 'unhandled_streak': k, 'first_seen_at': _day(oldest)}
            for s, k, c in groups for _ in range(c)]


# T1 / T2

def test_normalize_road_groups_spelling_variants():
    assert normalize_road('Jl. Merdeka, Bandung') == 'merdeka'
    assert normalize_road('jalan  MERDEKA') == 'merdeka'
    assert normalize_road('Jl. Ir. H. Juanda (Dago)') == 'ir h juanda dago'
    assert normalize_road('  ...  ') == 'tanpa-nama'


@pytest.mark.parametrize('ages, pots, oldest, expected', [
    ([10, 25, 40, 100], [('belum_ditangani', 1, 2), ('belum_ditangani', 2, 1), ('sedang_dikerjakan', 0, 1),
                         ('sudah_ditangani', 0, 1)], 120, 55.6),
    ([5], [('baru', 0, 6)], 5, 39.4),
    ([200, 210], [('sedang_dikerjakan', 0, 4)], 210, 30.4),
    ([200, 210], [('belum_ditangani', 1, 4)], 210, 45.0),
    ([15, 30, 60], [('belum_ditangani', 1, 2), ('baru', 0, 1)], 60, 47.8),
])
def test_score_matches_reference_values(ages, pots, oldest, expected):
    result = score_segment(_potholes(*pots, oldest=oldest), [_day(a) for a in ages], NOW)
    assert result['score'] == expected
    assert result['active'] is True


def test_old_reports_and_finished_potholes_do_not_count():
    old = score_segment(_potholes(('baru', 0, 1), oldest=1), [_day(366)], NOW)
    assert old['factors']['R'] == 0
    done = score_segment(_potholes(('sudah_ditangani', 0, 3), oldest=300), [_day(300)], NOW)
    assert done['active'] is False
    assert done['factors']['P'] == 0 and done['factors']['U'] == 0


def test_streak_weight_is_capped():
    three = score_segment(_potholes(('belum_ditangani', 3, 1), oldest=0), [], NOW)['factors']['P']
    ten = score_segment(_potholes(('belum_ditangani', 10, 1), oldest=0), [], NOW)['factors']['P']
    assert three == ten == 1.5


def test_initialize_leaves_user_version_alone_in_both_orders(tmp_path):
    for order in ('batch_first', 'prio_first'):
        path = tmp_path / f'{order}.sqlite'
        batch, prio = BatchStore(path), PriorityStore(path)
        for step in (batch, prio, batch, prio) if order == 'batch_first' else (prio, batch, prio, batch):
            step.initialize()
        with sqlite3.connect(path) as conn:
            assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {'prio_segments', 'prio_potholes', 'prio_cycles', 'prio_tasks', 'reports'} <= tables
            assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]


def test_status_history_is_immutable(tmp_path):
    clock = Clock()
    store = PriorityStore(tmp_path / 'db.sqlite', clock)
    store.initialize()
    store.seed_demo()
    with sqlite3.connect(store.path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match='riwayat'):
            conn.execute("UPDATE prio_status_history SET note='x'")
        with pytest.raises(sqlite3.IntegrityError, match='riwayat'):
            conn.execute('DELETE FROM prio_status_history')


# T3 sinkronisasi

def _seed_reviewed(store, runtime, report_id, batch_id, attempt_id, frames, *, road='Jl. Merdeka',
                   observed='2026-12-01', confirmed=None, disposition='confirmed'):
    """frames: {frame_index: [box, ...]}; confirmed: ids Tepat (default semua)."""
    _insert_report(store, report_id, (report_id[0] * 64), road=road, observed=observed)
    store.select(report_id)
    store.start_batch(batch_id)
    store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=60.0, now=1000.0)
    prov = AttemptProvenance(report_id, batch_id, attempt_id, 'sim-m', 'sim-w', 'cfg-1', 'none', 'time-2.0s')
    store.claim_next_attempt(batch_id, 'w1', 'tok-1', lambda _b, _r: prov, ttl_seconds=60.0, now=1000.0)
    ref = runtime.evidence.save(b'P6\n32 24\n255\n' + b'\x00' * (32 * 24 * 3))
    entries, ids = [], []
    for frame_index, boxes in frames.items():
        frame = Frame(32, 24, frame_index, frame_index * 500.0)
        for idx, box in enumerate(boxes):
            det_id = f'{attempt_id}:{frame_index}:{idx}'
            ids.append(det_id)
            entries.append((det_id, Detection(frame, 'pothole', 0.85, box), ref))
    cov = TimeSamplingReport(4, len(frames), 0, 1500.0, max(frames) * 500.0, 2.0, 1.5, 2.0)
    store.publish_verified_attempt(
        attempt_id, 'w1', entries, coverage=cov,
        frame_evidence=[(i, i * 500.0, ref) for i in frames], evidence_store=runtime.evidence,
        lease_token='tok-1', now=1000.0)
    store.release_worker_lease('w1', 'tok-1')
    store.close_batch(batch_id)
    judged = ids if confirmed is None else confirmed
    store.submit_review(report_id, attempt_id, disposition, reviewer='admin',
                        detection_judgments={d: ('confirmed' if d in judged else 'false_positive') for d in ids}
                        if disposition == 'confirmed' else None,
                        expected_review_id=NO_REVIEW_TOKEN)
    return ids


@pytest.fixture
def stores(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    clock = Clock()
    batch = BatchStore(tmp_path / 'db.sqlite')
    batch.initialize()
    prio = PriorityStore(tmp_path / 'db.sqlite', clock)
    prio.initialize()
    with StorageRuntime(root, max_storage_bytes=500_000, max_entries=100,
                        max_upload_bytes=100_000, max_evidence_bytes=20_000) as runtime:
        yield batch, prio, runtime, clock


def _rows(store, sql, *args):
    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, args).fetchall()


def test_sync_counts_lower_bound_per_frame_and_is_idempotent(stores):
    batch, prio, runtime, _ = stores
    # frame 0: 3 kotak Tepat; frame 1: 1 kotak Tepat -> batas bawah 3 lubang, bukan 4
    _seed_reviewed(batch, runtime, 'r1', 'b1', 'a1',
                   {0: [(1, 1, 8, 8), (10, 1, 18, 8), (20, 1, 30, 8)], 1: [(2, 10, 10, 20)]})
    first = prio.sync_from_reviews()
    assert first['created'] == 3
    assert prio.sync_from_reviews()['created'] == 0
    potholes = _rows(prio, 'SELECT * FROM prio_potholes')
    assert len(potholes) == 3 and {p['status'] for p in potholes} == {'baru'}
    assert {p['first_seen_at'] for p in potholes} == {'2026-12-01'}
    assert len(_rows(prio, 'SELECT * FROM prio_status_history')) == 3
    seg = prio.overview()['segments']
    assert len(seg) == 1 and seg[0]['name'] == 'Jl. Merdeka'
    assert seg[0]['potholes']['aktif'] == 3 and seg[0]['reports']['counted'] == 1


def test_unconfirmed_review_retracts_and_report_is_not_counted(stores):
    batch, prio, runtime, _ = stores
    _seed_reviewed(batch, runtime, 'r1', 'b1', 'a1', {0: [(1, 1, 8, 8)]})
    _seed_reviewed(batch, runtime, 'r2', 'b2', 'a2', {0: [(1, 1, 8, 8)]}, road='jalan merdeka',
                   disposition='no_confirmed_finding')
    prio.sync_from_reviews()
    seg = prio.overview()['segments']
    assert len(seg) == 1                     # dua ejaan, satu ruas
    assert seg[0]['reports']['counted'] == 1 and seg[0]['potholes']['aktif'] == 1
    # tinjauan baru pada r1 menjadi tidak mengonfirmasi -> lubang dicabut
    batch.submit_review('r1', 'a1', 'no_confirmed_finding', reviewer='admin',
                        expected_review_id=_rows(batch, 'SELECT id FROM reviews WHERE report_id=?', 'r1')[0]['id'])
    assert prio.sync_from_reviews()['retracted'] == 1
    assert prio.overview()['segments'] == []
    assert _rows(prio, "SELECT source FROM prio_status_history WHERE source='dicabut'")


def test_sync_without_batch_tables_is_a_noop(tmp_path):
    store = PriorityStore(tmp_path / 'only.sqlite')
    store.initialize()
    assert store.sync_from_reviews() == {'reports': 0, 'created': 0, 'retracted': 0}


# T4 siklus

def _setup_three(stores):
    batch, prio, runtime, clock = stores
    _seed_reviewed(batch, runtime, 'r1', 'b1', 'a1', {0: [(1, 1, 8, 8), (10, 1, 18, 8), (20, 1, 30, 8)]})
    prio.sync_from_reviews()
    return prio, clock


def test_scheduled_cycle_opens_after_interval_and_only_once(stores):
    prio, clock = _setup_three(stores)
    assert prio.ensure_cycle() is None
    clock.advance(days=89)
    assert prio.ensure_cycle() is None
    clock.advance(days=2)
    cycle = prio.ensure_cycle()
    assert cycle['trigger'] == 'jadwal' and cycle['progress'] == {'dijawab': 0, 'total': 3}
    assert prio.ensure_cycle()['id'] == cycle['id']
    assert len(_rows(prio, 'SELECT * FROM prio_cycles')) == 1


def test_answers_change_status_and_finished_potholes_leave_next_cycle(stores):
    prio, clock = _setup_three(stores)
    cycle = prio.run_now()
    tasks = _rows(prio, 'SELECT id, pothole_id FROM prio_tasks WHERE cycle_id=? ORDER BY id', cycle['id'])
    prio.answer_task(tasks[0]['id'], 'sudah_ditangani', 'sudah ditambal')
    prio.answer_task(tasks[1]['id'], 'sedang_dikerjakan')
    prio.answer_task(tasks[2]['id'], 'belum_ditangani')
    status = {r['id']: (r['status'], r['unhandled_streak']) for r in _rows(prio, 'SELECT * FROM prio_potholes')}
    assert status[tasks[0]['pothole_id']] == ('sudah_ditangani', 0)
    assert status[tasks[1]['pothole_id']] == ('sedang_dikerjakan', 0)
    assert status[tasks[2]['pothole_id']] == ('belum_ditangani', 1)
    # menjawab ulang tidak menggandakan streak
    prio.answer_task(tasks[2]['id'], 'belum_ditangani', 'masih sama')
    assert _rows(prio, 'SELECT unhandled_streak FROM prio_potholes WHERE id=?', tasks[2]['pothole_id'])[0][0] == 1
    assert prio.verification_view()['cycle']['progress'] == {'dijawab': 3, 'total': 3}
    prio.close_now()
    with pytest.raises(PriorityConflict):
        prio.answer_task(tasks[0]['id'], 'belum_ditangani')
    clock.advance(days=1)
    second = prio.run_now()
    assert second['progress']['total'] == 2          # yang sudah ditangani tidak ikut siklus berikutnya
    # belum ditangani lagi di siklus ini -> streak 2
    t2 = _rows(prio, 'SELECT id FROM prio_tasks WHERE cycle_id=? AND pothole_id=?', second['id'], tasks[2]['pothole_id'])[0]
    prio.answer_task(t2['id'], 'belum_ditangani')
    assert _rows(prio, 'SELECT unhandled_streak FROM prio_potholes WHERE id=?', tasks[2]['pothole_id'])[0][0] == 2


def test_expired_tasks_become_unhandled_and_raise_score(stores):
    prio, clock = _setup_three(stores)
    before = prio.overview()['segments'][0]['score']
    prio.run_now()
    clock.advance(days=31)
    prio.ensure_cycle()                              # tenggat lewat -> siklus ditutup otomatis
    assert _rows(prio, "SELECT count(*) FROM prio_cycles WHERE state='open'")[0][0] == 0
    seg = prio.overview()['segments'][0]
    assert seg['unconfirmed_last_cycle'] == 3
    assert seg['potholes']['belum_ditangani'] == 3 and seg['score'] > before
    assert {r['source'] for r in _rows(prio, 'SELECT source FROM prio_status_history WHERE to_status=?', 'belum_ditangani')} == {'kedaluwarsa'}


def test_manual_controls_validate_state(stores):
    prio, _ = _setup_three(stores)
    with pytest.raises(PriorityConflict):
        prio.close_now()
    with pytest.raises(PriorityNotFound):
        prio.answer_task('nope', 'sudah_ditangani')
    with pytest.raises(ValueError):
        prio.answer_task('nope', 'ditangani')
    with pytest.raises(ValueError):
        prio.set_interval(5)
    assert prio.set_interval(6)['interval_months'] == 6


def test_run_now_requires_active_potholes(tmp_path):
    store = PriorityStore(tmp_path / 'db.sqlite')
    store.initialize()
    with pytest.raises(PriorityConflict):
        store.run_now()


def test_overview_sorting_and_validation(tmp_path):
    store = PriorityStore(tmp_path / 'db.sqlite', Clock())
    store.initialize()
    store.seed_demo()
    base = store.overview()['segments']
    assert [s['name'] for s in base][:3] == ['Jl. Merdeka', 'Jl. Soekarno-Hatta', 'Jl. Ir. H. Juanda (Dago)']
    assert [s['score'] for s in base][:5] == [55.6, 47.8, 39.4, 30.4, 20.4]
    assert base[-1]['name'] == 'Jl. Cihampelas' and base[-1]['active'] is False
    assert store.overview('potholes')['segments'][0]['name'] == 'Jl. Ir. H. Juanda (Dago)'
    assert store.overview('age')['segments'][0]['name'] == 'Jl. Riau'
    assert store.overview('reports')['segments'][0]['name'] == 'Jl. Merdeka'
    assert store.overview('unhandled')['segments'][0]['name'] == 'Jl. Merdeka'
    assert [s['name'] for s in store.overview('name', 'asc')['segments']][0] == 'Jl. Cihampelas'
    with pytest.raises(ValueError):
        store.overview('foo')
    with pytest.raises(ValueError):
        store.overview('score', 'up')


# T8 alur demo

def test_demo_flow_changes_ranking_and_marks_unconfirmed(tmp_path):
    clock = Clock()
    store = PriorityStore(tmp_path / 'db.sqlite', clock)
    store.initialize()
    assert store.seed_demo()['segments_added'] and store.seed_demo()['segments_added'] == []
    assert store.ensure_cycle() is None              # tidak ada siklus terbuka sebelum demo
    before = {s['name']: s for s in store.overview()['segments']}
    assert before['Jl. Riau']['rank'] > before['Jl. Ir. H. Juanda (Dago)']['rank']
    assert before['Jl. Soekarno-Hatta']['unconfirmed_last_cycle'] == 2
    cycle = store.run_now()
    view = store.verification_view()
    assert view['cycle']['id'] == cycle['id'] and view['cycle']['progress']['total'] == 18
    riau = next(g for g in view['groups'] if g['segment']['name'] == 'Jl. Riau')
    for task in riau['tasks']:
        store.answer_task(task['task_id'], 'belum_ditangani')
    store.close_now()
    after = {s['name']: s for s in store.overview()['segments']}
    assert after['Jl. Riau']['score'] == 45.0
    assert after['Jl. Ir. H. Juanda (Dago)']['score'] == 41.8
    assert after['Jl. Riau']['rank'] < after['Jl. Ir. H. Juanda (Dago)']['rank']
    assert after['Jl. Ir. H. Juanda (Dago)']['unconfirmed_last_cycle'] == 6
    assert after['Jl. Riau']['unconfirmed_last_cycle'] == 0
    assert after['Jl. Riau']['rank_change'] == 1 and after['Jl. Ir. H. Juanda (Dago)']['rank_change'] == -1
    detail = store.segment_detail(after['Jl. Riau']['id'])
    assert len(detail['potholes']) == 4 and all(p['status'] == 'belum_ditangani' for p in detail['potholes'])
    assert detail['potholes'][0]['history'][-1]['source'] == 'verifikasi'
    with pytest.raises(PriorityNotFound):
        store.segment_detail('nope')
