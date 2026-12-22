"""Prioritas ruas jalan dan verifikasi berkala (dashboard pemerintah).

Modul ini sengaja terpisah dari ``BatchStore``: tabel ``prio_*`` dibuat di berkas SQLite yang
sama, tetapi ``PRAGMA user_version`` milik BatchStore tidak disentuh, dan tabel lama
(reports, reviews, detections, ...) hanya dibaca, tidak pernah ditulis.

Istilah:
* ruas      : kelompok laporan dengan teks lokasi yang sama setelah dinormalisasi.
* lubang    : entitas yang dicatat dari tinjauan admin ``confirmed``. Jumlahnya adalah batas
              bawah (kotak Tepat pada frame dengan kotak Tepat terbanyak), bukan jumlah kotak
              deteksi dan belum ditautkan antar laporan.
* siklus    : putaran verifikasi berkala; setiap lubang aktif mendapat satu tugas konfirmasi.
"""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import calendar
import json
import re
import secrets
import sqlite3
import time

STATUSES = ('baru', 'belum_ditangani', 'sedang_dikerjakan', 'sudah_ditangani')
RESPONSES = ('belum_ditangani', 'sedang_dikerjakan', 'sudah_ditangani')
INTERVALS = (3, 6, 12)
SORT_KEYS = ('score', 'potholes', 'reports', 'age', 'unhandled', 'name')

DEFAULTS = {
    'weights': {'P': 0.45, 'R': 0.35, 'U': 0.20},
    'k': {'P': 4.0, 'R': 2.0, 'U': 90.0},
    'half_life_days': 90.0,
    'max_report_age_days': 365,
    'status_weights': {'baru': 1.0, 'sedang_dikerjakan': 0.3, 'sudah_ditangani': 0.0},
    'streak_base': 1.0,
    'streak_step': 0.25,
    'streak_max': 1.5,
    'interval_months': 3,
    'response_days': 30,
}


class PriorityConflict(ValueError):
    """Operasi tidak boleh dilakukan pada keadaan sekarang (HTTP 409)."""


class PriorityNotFound(LookupError):
    """Data tidak ditemukan (HTTP 404)."""


# Waktu dan teks

def _iso(dt):
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def _parse_iso(text):
    return datetime.strptime(text.replace('Z', '+0000'), '%Y-%m-%dT%H:%M:%S.%f%z')


def _to_dt(now):
    value = time.time() if now is None else now
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


def _parse_date(text):
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def add_months(dt, months):
    index = dt.month - 1 + months
    year, month = dt.year + index // 12, index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


_STOP = {'jl', 'jln', 'jalan', 'kota', 'bandung', 'kab'}


def normalize_road(text):
    """'Jl. Merdeka, Bandung' dan 'jalan merdeka' menjadi 'merdeka'."""
    tokens = [t for t in re.sub(r'[^0-9a-z]+', ' ', str(text or '').lower()).split() if t not in _STOP]
    return ' '.join(tokens) or 'tanpa-nama'


def display_name(raw):
    return re.sub(r'\s+', ' ', str(raw or '')).strip()[:120] or 'Tanpa nama'


# Rumus (murni)

def status_weight(status, streak=0, cfg=DEFAULTS):
    if status == 'belum_ditangani':
        return min(cfg['streak_base'] + cfg['streak_step'] * max(int(streak), 1), cfg['streak_max'])
    return cfg['status_weights'].get(status, 0.0)


def report_weight(age_days, cfg=DEFAULTS):
    if age_days > cfg['max_report_age_days']:
        return 0.0
    return 2 ** (-max(age_days, 0) / cfg['half_life_days'])


def _sat(x, k):
    return x / (x + k) if x > 0 else 0.0


def score_segment(potholes, report_dates, now, cfg=DEFAULTS):
    """potholes: dict berisi status, unhandled_streak, first_seen_at (aktif saja);
    report_dates: tanggal rekaman laporan yang dihitung; now: datetime."""
    today = now.date()
    active = [p for p in potholes if p['status'] != 'sudah_ditangani']
    P = sum(status_weight(p['status'], p.get('unhandled_streak', 0), cfg) for p in active)
    ages = []
    for text in report_dates:
        d = _parse_date(text)
        if d is not None:
            ages.append((today - d).days)
    R = sum(report_weight(a, cfg) for a in ages)
    U = 0
    for p in active:
        d = _parse_date(p['first_seen_at'])
        if d is not None:
            U = max(U, (today - d).days)
    w, k = cfg['weights'], cfg['k']
    nP, nR, nU = _sat(P, k['P']), _sat(R, k['R']), _sat(U, k['U'])
    parts = {'P': 100 * w['P'] * nP, 'R': 100 * w['R'] * nR, 'U': 100 * w['U'] * nU}
    return {
        'score': round(sum(parts.values()), 1),
        'active': P > 0,
        'factors': {
            'P': round(P, 2), 'R': round(R, 2), 'U': int(U),
            'nP': round(nP, 3), 'nR': round(nR, 3), 'nU': round(nU, 3),
            'contrib_P': round(parts['P'], 1), 'contrib_R': round(parts['R'], 1),
            'contrib_U': round(parts['U'], 1),
        },
        'reports_last_90_days': sum(1 for a in ages if a <= 90),
    }


def formula_description(cfg=DEFAULTS):
    return {
        'weights': cfg['weights'], 'k': cfg['k'], 'half_life_days': cfg['half_life_days'],
        'status_weights': {
            'baru': cfg['status_weights']['baru'],
            'belum_ditangani': f"{cfg['streak_base']}+{cfg['streak_step']}×siklus berturut-turut, maks {cfg['streak_max']}",
            'sedang_dikerjakan': cfg['status_weights']['sedang_dikerjakan'],
            'sudah_ditangani': 0,
        },
        'text': ('Skor = 100 × (0,45·n(P;4) + 0,35·n(R;2) + 0,20·n(U;90)), n(x;k) = x/(x+k). '
                 'P = jumlah bobot lubang aktif menurut statusnya; R = jumlah laporan terkonfirmasi dengan bobot '
                 'separuh setiap 90 hari (maks. 365 hari); U = umur (hari) lubang aktif tertua.'),
        'definition': ('Lubang = lubang yang dicatat dari tinjauan admin yang dikonfirmasi (batas bawah: kotak Tepat '
                       'pada frame dengan kotak Tepat terbanyak), bukan jumlah kotak deteksi. Lubang yang sama pada '
                       'dua laporan berbeda belum ditautkan, jadi bisa terhitung dua kali.'),
    }


# Penyimpanan

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS prio_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prio_segments (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  norm_key TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL CHECK(source IN ('nyata','contoh')),
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prio_segment_reports (
  report_id TEXT PRIMARY KEY,
  segment_id TEXT NOT NULL REFERENCES prio_segments(id),
  observed_date TEXT NOT NULL,
  source TEXT NOT NULL CHECK(source IN ('nyata','contoh')),
  counted INTEGER NOT NULL CHECK(counted IN (0,1)),
  synced_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prio_potholes (
  id TEXT PRIMARY KEY,
  segment_id TEXT NOT NULL REFERENCES prio_segments(id),
  report_id TEXT NOT NULL,
  review_id TEXT,
  detection_id TEXT,
  label TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('baru','belum_ditangani','sedang_dikerjakan','sudah_ditangani')),
  unhandled_streak INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT NOT NULL,
  status_changed_at TEXT NOT NULL,
  retracted_at TEXT,
  source TEXT NOT NULL CHECK(source IN ('nyata','contoh')),
  created_at TEXT NOT NULL,
  UNIQUE(report_id, detection_id)
);
CREATE TABLE IF NOT EXISTS prio_cycles (
  id TEXT PRIMARY KEY,
  period_start TEXT NOT NULL UNIQUE,
  interval_months INTEGER NOT NULL CHECK(interval_months IN (3,6,12)),
  due_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','closed')),
  trigger TEXT NOT NULL CHECK(trigger IN ('jadwal','manual','contoh')),
  created_at TEXT NOT NULL,
  closed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS prio_one_open_cycle ON prio_cycles(state) WHERE state = 'open';
CREATE TABLE IF NOT EXISTS prio_tasks (
  id TEXT PRIMARY KEY,
  cycle_id TEXT NOT NULL REFERENCES prio_cycles(id),
  pothole_id TEXT NOT NULL REFERENCES prio_potholes(id),
  status_before TEXT NOT NULL,
  streak_before INTEGER NOT NULL DEFAULT 0,
  response TEXT CHECK(response IN ('belum_ditangani','sedang_dikerjakan','sudah_ditangani')),
  outcome TEXT NOT NULL DEFAULT 'menunggu' CHECK(outcome IN ('menunggu','dijawab','kedaluwarsa')),
  responded_by TEXT, responded_at TEXT, note TEXT,
  UNIQUE(cycle_id, pothole_id)
);
CREATE TABLE IF NOT EXISTS prio_status_history (
  id TEXT PRIMARY KEY,
  pothole_id TEXT NOT NULL REFERENCES prio_potholes(id),
  from_status TEXT,
  to_status TEXT NOT NULL,
  source TEXT NOT NULL CHECK(source IN ('dibuat','verifikasi','kedaluwarsa','dicabut','contoh')),
  task_id TEXT,
  actor TEXT NOT NULL,
  at TEXT NOT NULL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS prio_snapshots (
  cycle_id TEXT NOT NULL REFERENCES prio_cycles(id),
  segment_id TEXT NOT NULL REFERENCES prio_segments(id),
  rank INTEGER NOT NULL,
  score REAL NOT NULL,
  factors_json TEXT NOT NULL,
  PRIMARY KEY(cycle_id, segment_id)
);
CREATE TRIGGER IF NOT EXISTS prio_history_no_update BEFORE UPDATE ON prio_status_history
  BEGIN SELECT RAISE(ABORT, 'riwayat status tidak bisa diubah'); END;
CREATE TRIGGER IF NOT EXISTS prio_history_no_delete BEFORE DELETE ON prio_status_history
  BEGIN SELECT RAISE(ABORT, 'riwayat status tidak bisa dihapus'); END;
'''


def _token():
    return secrets.token_hex(8)


class PriorityStore:
    def __init__(self, path, clock=time.time):
        self.path = str(path)
        self.clock = clock

    # Infrastruktur
    @contextmanager
    def _tx(self, write=True):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        try:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def _now(self, now=None):
        return _to_dt(self.clock() if now is None else now)

    @staticmethod
    def _has_tables(conn, names):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return all(n in have for n in names)

    def initialize(self):
        with self._tx() as conn:
            for statement in self._statements():
                conn.execute(statement)
            conn.execute("INSERT OR IGNORE INTO prio_meta(key, value) VALUES ('schema_version', '1')")
            conn.execute("INSERT OR IGNORE INTO prio_meta(key, value) VALUES ('interval_months', ?)",
                         (str(DEFAULTS['interval_months']),))
            conn.execute("INSERT OR IGNORE INTO prio_meta(key, value) VALUES ('response_days', ?)",
                         (str(DEFAULTS['response_days']),))

    @staticmethod
    def _statements():
        statement = ''
        for line in _SCHEMA.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                yield statement
                statement = ''

    # Pengaturan
    def get_settings(self):
        with self._tx(write=False) as conn:
            return self._settings(conn)

    @staticmethod
    def _settings(conn):
        rows = {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM prio_meta')}
        return {
            'interval_months': int(rows.get('interval_months', DEFAULTS['interval_months'])),
            'response_days': int(rows.get('response_days', DEFAULTS['response_days'])),
        }

    def set_interval(self, months):
        if months not in INTERVALS:
            raise ValueError('Interval harus 3, 6, atau 12 bulan')
        with self._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO prio_meta(key, value) VALUES ('interval_months', ?)", (str(months),))
        return self.get_settings()

    # Ruas
    @staticmethod
    def _ensure_segment(conn, raw, now_iso, source='nyata', key=None):
        key = key or normalize_road(raw)
        row = conn.execute('SELECT id FROM prio_segments WHERE norm_key=?', (key,)).fetchone()
        if row:
            return row['id']
        seg_id = _token()
        conn.execute('INSERT INTO prio_segments(id, name, norm_key, source, created_at) VALUES (?,?,?,?,?)',
                     (seg_id, display_name(raw), key, source, now_iso))
        return seg_id

    @staticmethod
    def _history(conn, pothole_id, from_status, to_status, source, actor, now_iso, note=None, task_id=None):
        conn.execute(
            'INSERT INTO prio_status_history(id, pothole_id, from_status, to_status, source, task_id, actor, at, note)'
            ' VALUES (?,?,?,?,?,?,?,?,?)',
            (_token(), pothole_id, from_status, to_status, source, task_id, actor, now_iso, note))

    # Sinkronisasi dari tinjauan admin
    def sync_from_reviews(self, now=None):
        now_dt = self._now(now)
        now_iso = _iso(now_dt)
        summary = {'reports': 0, 'created': 0, 'retracted': 0}
        with self._tx() as conn:
            if not self._has_tables(conn, ('reports', 'reviews', 'detections', 'review_detection_judgments')):
                return summary
            rows = conn.execute(
                """SELECT r.id AS report_id, r.road_location, r.observed_date, r.received_at,
                          rv.id AS review_id, rv.disposition
                   FROM reports r
                   JOIN reviews rv ON rv.rowid = (SELECT MAX(x.rowid) FROM reviews x WHERE x.report_id = r.id)
                   ORDER BY r.received_at, r.id""").fetchall()
            for row in rows:
                observed = row['observed_date'] or (row['received_at'] or '')[:10]
                if not row['road_location'] or _parse_date(observed) is None:
                    continue
                summary['reports'] += 1
                seg_id = self._ensure_segment(conn, row['road_location'], now_iso)
                counted = 1 if row['disposition'] == 'confirmed' else 0
                conn.execute(
                    """INSERT INTO prio_segment_reports(report_id, segment_id, observed_date, source, counted, synced_at)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(report_id) DO UPDATE SET counted=excluded.counted,
                         observed_date=excluded.observed_date, synced_at=excluded.synced_at""",
                    (row['report_id'], seg_id, observed[:10], 'nyata', counted, now_iso))
                self._reconcile_potholes(conn, row, seg_id, observed[:10], counted, now_iso, summary)
        return summary

    @staticmethod
    def _desired_detections(conn, review_id):
        rows = conn.execute(
            """SELECT d.id, d.frame_index, d.x1
               FROM review_detection_judgments j
               JOIN detections d ON d.id = j.detection_id AND d.attempt_id = j.attempt_id
               WHERE j.review_id = ? AND j.judgment = 'confirmed'""", (review_id,)).fetchall()
        frames = {}
        for r in rows:
            frames.setdefault(r['frame_index'], []).append((r['x1'], r['id']))
        if not frames:
            return [None]
        best = min(frames, key=lambda f: (-len(frames[f]), f))
        return [det_id for _, det_id in sorted(frames[best])]

    def _reconcile_potholes(self, conn, row, seg_id, observed, counted, now_iso, summary):
        report_id = row['report_id']
        existing = conn.execute('SELECT * FROM prio_potholes WHERE report_id=?', (report_id,)).fetchall()
        by_key = {e['detection_id']: e for e in existing}
        desired = self._desired_detections(conn, row['review_id']) if counted else []
        for key, e in by_key.items():
            if key in desired:
                if e['retracted_at'] is not None:
                    conn.execute('UPDATE prio_potholes SET retracted_at=NULL, review_id=? WHERE id=?',
                                 (row['review_id'], e['id']))
                    self._history(conn, e['id'], e['status'], e['status'], 'dibuat', 'sistem', now_iso,
                                  'tinjauan kembali dikonfirmasi')
            elif e['retracted_at'] is None:
                conn.execute('UPDATE prio_potholes SET retracted_at=? WHERE id=?', (now_iso, e['id']))
                self._history(conn, e['id'], e['status'], e['status'], 'dicabut', 'sistem', now_iso,
                              'tinjauan terakhir tidak lagi mengonfirmasi lubang ini')
                summary['retracted'] += 1
        n = len(existing)
        for key in desired:
            if key in by_key:
                continue
            n += 1
            pid = _token()
            conn.execute(
                """INSERT INTO prio_potholes(id, segment_id, report_id, review_id, detection_id, label, status,
                       unhandled_streak, first_seen_at, status_changed_at, retracted_at, source, created_at)
                   VALUES (?,?,?,?,?,?, 'baru', 0, ?, ?, NULL, 'nyata', ?)""",
                (pid, seg_id, report_id, row['review_id'], key, f'Lubang {n} · laporan {report_id[:8]}',
                 observed, now_iso, now_iso))
            self._history(conn, pid, None, 'baru', 'dibuat', 'sistem', now_iso, 'dicatat dari tinjauan admin')
            summary['created'] += 1

    # Perhitungan semua ruas
    def _compute_all(self, conn, now_dt):
        cfg = DEFAULTS
        segments = conn.execute('SELECT * FROM prio_segments').fetchall()
        potholes, reports = {}, {}
        for p in conn.execute('SELECT * FROM prio_potholes WHERE retracted_at IS NULL'):
            potholes.setdefault(p['segment_id'], []).append(dict(p))
        for r in conn.execute('SELECT segment_id, observed_date FROM prio_segment_reports WHERE counted=1'):
            reports.setdefault(r['segment_id'], []).append(r['observed_date'])
        last_closed = conn.execute(
            "SELECT id, period_start FROM prio_cycles WHERE state='closed' ORDER BY period_start DESC LIMIT 1").fetchone()
        expired = {}
        if last_closed:
            for r in conn.execute(
                    """SELECT p.segment_id, count(*) AS n FROM prio_tasks t JOIN prio_potholes p ON p.id=t.pothole_id
                       WHERE t.cycle_id=? AND t.outcome='kedaluwarsa' AND p.retracted_at IS NULL GROUP BY p.segment_id""",
                    (last_closed['id'],)):
                expired[r['segment_id']] = r['n']
        latest = conn.execute('SELECT id FROM prio_cycles ORDER BY period_start DESC, created_at DESC LIMIT 1').fetchone()
        snap = {}
        if latest:
            snap = {r['segment_id']: r['rank'] for r in conn.execute(
                'SELECT segment_id, rank FROM prio_snapshots WHERE cycle_id=?', (latest['id'],))}
        items = []
        for seg in segments:
            plist, rdates = potholes.get(seg['id'], []), reports.get(seg['id'], [])
            if not plist and not rdates:
                continue
            res = score_segment(plist, rdates, now_dt, cfg)
            counts = {s: 0 for s in STATUSES}
            for p in plist:
                counts[p['status']] += 1
            counts['aktif'] = sum(counts[s] for s in STATUSES if s != 'sudah_ditangani')
            ages = [(now_dt.date() - _parse_date(p['first_seen_at'])).days for p in plist
                    if p['status'] != 'sudah_ditangani' and _parse_date(p['first_seen_at'])]
            items.append({
                'id': seg['id'], 'name': seg['name'], 'source': seg['source'],
                'score': res['score'], 'active': res['active'], 'factors': res['factors'],
                'potholes': counts,
                'reports': {'counted': len(rdates), 'last_90_days': res['reports_last_90_days']},
                'oldest_days': max(ages) if ages else 0,
                'unconfirmed_last_cycle': expired.get(seg['id'], 0),
                'last_closed_cycle': last_closed['period_start'] if last_closed else None,
            })
        items.sort(key=lambda s: (not s['active'], -s['score'], s['name'].lower()))
        for i, s in enumerate(items, 1):
            s['rank'] = i
            prev = snap.get(s['id'])
            s['rank_change'] = (prev - i) if prev is not None else None
        return items

    @staticmethod
    def _sorted(items, sort, direction):
        if sort not in SORT_KEYS:
            raise ValueError('sort tidak dikenal: ' + str(sort))
        if direction not in ('asc', 'desc'):
            raise ValueError('dir harus asc atau desc')
        keys = {
            'score': lambda s: (s['active'], s['score']),
            'potholes': lambda s: (s['potholes']['aktif'], s['score']),
            'reports': lambda s: (s['reports']['last_90_days'], s['reports']['counted'], s['score']),
            'age': lambda s: (s['oldest_days'], s['score']),
            'unhandled': lambda s: (s['potholes']['belum_ditangani'], s['score']),
            'name': lambda s: (s['name'].lower(),),
        }
        reverse = direction == 'desc'
        out = sorted(items, key=lambda s: s['name'].lower())
        out.sort(key=keys[sort], reverse=reverse)
        return out

    # Siklus
    def _cycle_dict(self, conn, row):
        total = conn.execute('SELECT count(*) FROM prio_tasks WHERE cycle_id=?', (row['id'],)).fetchone()[0]
        answered = conn.execute("SELECT count(*) FROM prio_tasks WHERE cycle_id=? AND outcome='dijawab'",
                                (row['id'],)).fetchone()[0]
        return {
            'id': row['id'], 'period_start': row['period_start'], 'due_at': row['due_at'], 'state': row['state'],
            'trigger': row['trigger'], 'interval_months': row['interval_months'], 'closed_at': row['closed_at'],
            'progress': {'dijawab': answered, 'total': total},
        }

    def _next_start(self, conn, now_dt):
        """Mulai siklus terjadwal berikutnya, atau None bila belum ada lubang/siklus."""
        settings = self._settings(conn)
        last = conn.execute('SELECT * FROM prio_cycles ORDER BY period_start DESC LIMIT 1').fetchone()
        if last:
            nxt = add_months(_parse_iso(last['period_start']), last['interval_months'])
        else:
            first = conn.execute('SELECT MIN(created_at) FROM prio_potholes WHERE retracted_at IS NULL').fetchone()[0]
            if not first:
                return None
            nxt = add_months(_parse_iso(first), settings['interval_months'])
        step = settings['interval_months']
        while add_months(nxt, step) <= now_dt:
            nxt = add_months(nxt, step)
        return nxt

    def _open_cycle(self, conn, now_dt, trigger, period_start):
        settings = self._settings(conn)
        cycle_id = _token()
        try:
            conn.execute(
                'INSERT INTO prio_cycles(id, period_start, interval_months, due_at, state, trigger, created_at)'
                " VALUES (?,?,?,?, 'open', ?, ?)",
                (cycle_id, _iso(period_start), settings['interval_months'],
                 _iso(now_dt + timedelta(days=settings['response_days'])), trigger, _iso(now_dt)))
        except sqlite3.IntegrityError as exc:
            raise PriorityConflict('Siklus untuk periode ini sudah ada atau masih ada siklus terbuka') from exc
        for p in conn.execute(
                "SELECT id, status, unhandled_streak FROM prio_potholes WHERE retracted_at IS NULL"
                " AND status != 'sudah_ditangani' ORDER BY created_at, id").fetchall():
            conn.execute('INSERT INTO prio_tasks(id, cycle_id, pothole_id, status_before, streak_before) VALUES (?,?,?,?,?)',
                         (_token(), cycle_id, p['id'], p['status'], p['unhandled_streak']))
        self._snapshot(conn, cycle_id, now_dt)
        return cycle_id

    def _snapshot(self, conn, cycle_id, now_dt):
        for s in self._compute_all(conn, now_dt):
            conn.execute('INSERT OR REPLACE INTO prio_snapshots(cycle_id, segment_id, rank, score, factors_json) VALUES (?,?,?,?,?)',
                         (cycle_id, s['id'], s['rank'], s['score'], json.dumps(s['factors'])))

    def _close_cycle(self, conn, cycle, now_dt):
        now_iso = _iso(now_dt)
        tasks = conn.execute("SELECT * FROM prio_tasks WHERE cycle_id=? AND outcome='menunggu'", (cycle['id'],)).fetchall()
        for t in tasks:
            pothole = conn.execute('SELECT * FROM prio_potholes WHERE id=?', (t['pothole_id'],)).fetchone()
            conn.execute("UPDATE prio_tasks SET outcome='kedaluwarsa' WHERE id=?", (t['id'],))
            if pothole['retracted_at'] is not None:
                continue
            conn.execute("UPDATE prio_potholes SET status='belum_ditangani', unhandled_streak=?, status_changed_at=? WHERE id=?",
                         (t['streak_before'] + 1, now_iso, pothole['id']))
            self._history(conn, pothole['id'], pothole['status'], 'belum_ditangani', 'kedaluwarsa', 'sistem', now_iso,
                          'tidak dikonfirmasi sampai tenggat', t['id'])
        conn.execute("UPDATE prio_cycles SET state='closed', closed_at=? WHERE id=?", (now_iso, cycle['id']))

    def ensure_cycle(self, now=None):
        """Idempoten: tutup siklus yang lewat tenggat, buka siklus terjadwal bila waktunya tiba."""
        now_dt = self._now(now)
        with self._tx() as conn:
            open_row = conn.execute("SELECT * FROM prio_cycles WHERE state='open'").fetchone()
            if open_row and _parse_iso(open_row['due_at']) <= now_dt:
                self._close_cycle(conn, open_row, now_dt)
                open_row = None
            if open_row:
                return self._cycle_dict(conn, open_row)
            nxt = self._next_start(conn, now_dt)
            if nxt is None or nxt > now_dt:
                return None
            if not conn.execute("SELECT 1 FROM prio_potholes WHERE retracted_at IS NULL AND status != 'sudah_ditangani'").fetchone():
                return None
            cycle_id = self._open_cycle(conn, now_dt, 'jadwal', nxt)
            return self._cycle_dict(conn, conn.execute('SELECT * FROM prio_cycles WHERE id=?', (cycle_id,)).fetchone())

    def run_now(self, now=None):
        """Demo: tutup siklus terbuka (tugas kosong kedaluwarsa), lalu buka siklus manual."""
        now_dt = self._now(now)
        with self._tx() as conn:
            if not conn.execute("SELECT 1 FROM prio_potholes WHERE retracted_at IS NULL AND status != 'sudah_ditangani'").fetchone():
                raise PriorityConflict('Belum ada lubang aktif untuk diverifikasi')
            open_row = conn.execute("SELECT * FROM prio_cycles WHERE state='open'").fetchone()
            if open_row:
                self._close_cycle(conn, open_row, now_dt)
            cycle_id = self._open_cycle(conn, now_dt, 'manual', now_dt)
            return self._cycle_dict(conn, conn.execute('SELECT * FROM prio_cycles WHERE id=?', (cycle_id,)).fetchone())

    def close_now(self, now=None):
        """Demo: anggap tenggat sudah lewat."""
        now_dt = self._now(now)
        with self._tx() as conn:
            open_row = conn.execute("SELECT * FROM prio_cycles WHERE state='open'").fetchone()
            if not open_row:
                raise PriorityConflict('Tidak ada siklus verifikasi yang sedang terbuka')
            self._close_cycle(conn, open_row, now_dt)
            return self._cycle_dict(conn, conn.execute('SELECT * FROM prio_cycles WHERE id=?', (open_row['id'],)).fetchone())

    def answer_task(self, task_id, response, note=None, actor='admin', now=None):
        if response not in RESPONSES:
            raise ValueError('response tidak valid')
        note = (note or '').strip()[:500] or None
        now_dt = self._now(now)
        now_iso = _iso(now_dt)
        with self._tx() as conn:
            task = conn.execute(
                'SELECT t.*, c.state AS cycle_state FROM prio_tasks t JOIN prio_cycles c ON c.id=t.cycle_id WHERE t.id=?',
                (task_id,)).fetchone()
            if task is None:
                raise PriorityNotFound('Tugas verifikasi tidak ditemukan')
            if task['cycle_state'] != 'open':
                raise PriorityConflict('Siklus verifikasi ini sudah ditutup')
            pothole = conn.execute('SELECT * FROM prio_potholes WHERE id=?', (task['pothole_id'],)).fetchone()
            if pothole['retracted_at'] is not None:
                raise PriorityConflict('Lubang ini sudah dicabut dari daftar')
            streak = task['streak_before'] + 1 if response == 'belum_ditangani' else 0
            changed = task['outcome'] != 'dijawab' or task['response'] != response
            conn.execute(
                "UPDATE prio_tasks SET response=?, outcome='dijawab', responded_by=?, responded_at=?, note=? WHERE id=?",
                (response, actor, now_iso, note, task_id))
            conn.execute('UPDATE prio_potholes SET status=?, unhandled_streak=?, status_changed_at=? WHERE id=?',
                         (response, streak, now_iso, pothole['id']))
            if changed:
                self._history(conn, pothole['id'], pothole['status'], response, 'verifikasi', actor, now_iso, note, task_id)
            return {'task_id': task_id, 'pothole_id': pothole['id'], 'status': response, 'unhandled_streak': streak}

    # Pembacaan untuk API
    def refresh(self, now=None):
        self.sync_from_reviews(now)
        return self.ensure_cycle(now)

    def overview(self, sort='score', direction='desc', now=None):
        now_dt = self._now(now)
        with self._tx(write=False) as conn:
            items = self._compute_all(conn, now_dt)
            ordered = self._sorted(items, sort, direction)
            open_row = conn.execute("SELECT * FROM prio_cycles WHERE state='open'").fetchone()
            nxt = self._next_start(conn, now_dt) if not open_row else add_months(
                _parse_iso(open_row['period_start']), open_row['interval_months'])
            return {
                'formula': formula_description(), 'generated_at': _iso(now_dt),
                'sort': sort, 'dir': direction,
                'cycle': self._cycle_dict(conn, open_row) if open_row else None,
                'next_cycle_at': _iso(nxt) if nxt else None,
                'settings': self._settings(conn),
                'summary': {'segments_active': sum(1 for s in items if s['active']),
                            'potholes_active': sum(s['potholes']['aktif'] for s in items)},
                'segments': ordered,
            }

    @staticmethod
    def _box_info(conn, detection_id, report_id):
        if not detection_id or not PriorityStore._has_tables(conn, ('detections', 'detection_evidence')):
            return None, None
        d = conn.execute(
            """SELECT d.frame_width, d.frame_height, d.x1, d.y1, d.x2, d.y2, d.confidence, e.evidence_ref
               FROM detections d LEFT JOIN detection_evidence e ON e.detection_id = d.id WHERE d.id=?""",
            (detection_id,)).fetchone()
        if d is None:
            return None, None
        box = {k: d[k] for k in ('frame_width', 'frame_height', 'x1', 'y1', 'x2', 'y2', 'confidence')}
        url = f"/admin/reports/{report_id}/evidence/{d['evidence_ref']}" if d['evidence_ref'] else None
        return box, url

    def segment_detail(self, segment_id, now=None):
        now_dt = self._now(now)
        with self._tx(write=False) as conn:
            seg = next((s for s in self._compute_all(conn, now_dt) if s['id'] == segment_id), None)
            if seg is None:
                raise PriorityNotFound('Ruas tidak ditemukan')
            potholes = []
            for p in conn.execute('SELECT * FROM prio_potholes WHERE segment_id=? AND retracted_at IS NULL '
                                  'ORDER BY created_at, label', (segment_id,)):
                box, url = self._box_info(conn, p['detection_id'], p['report_id'])
                history = [{'from': h['from_status'], 'to': h['to_status'], 'source': h['source'], 'at': h['at'],
                            'actor': h['actor'], 'note': h['note']}
                           for h in conn.execute('SELECT * FROM prio_status_history WHERE pothole_id=? ORDER BY at, rowid',
                                                 (p['id'],))]
                potholes.append({
                    'id': p['id'], 'label': p['label'], 'status': p['status'], 'unhandled_streak': p['unhandled_streak'],
                    'report_id': p['report_id'], 'first_seen_at': p['first_seen_at'],
                    'status_changed_at': p['status_changed_at'], 'source': p['source'],
                    'box': box, 'evidence_url': url, 'history': history})
            reports = [{'report_id': r['report_id'], 'observed_date': r['observed_date'], 'counted': bool(r['counted']),
                        'source': r['source']}
                       for r in conn.execute('SELECT * FROM prio_segment_reports WHERE segment_id=? '
                                             'ORDER BY observed_date DESC, report_id', (segment_id,))]
            return {'segment': seg, 'potholes': potholes, 'reports': reports, 'formula': formula_description()}

    def verification_view(self, now=None):
        now_dt = self._now(now)
        with self._tx(write=False) as conn:
            settings = self._settings(conn)
            open_row = conn.execute("SELECT * FROM prio_cycles WHERE state='open'").fetchone()
            ranks = {s['id']: s for s in self._compute_all(conn, now_dt)}
            groups, pending_new = [], 0
            if open_row:
                by_seg = {}
                for t in conn.execute(
                        """SELECT t.*, p.label, p.report_id, p.detection_id, p.first_seen_at, p.segment_id, p.source
                           FROM prio_tasks t JOIN prio_potholes p ON p.id = t.pothole_id
                           WHERE t.cycle_id=? AND p.retracted_at IS NULL ORDER BY p.created_at, p.label""",
                        (open_row['id'],)):
                    box, url = self._box_info(conn, t['detection_id'], t['report_id'])
                    by_seg.setdefault(t['segment_id'], []).append({
                        'task_id': t['id'],
                        'pothole': {'id': t['pothole_id'], 'label': t['label'], 'report_id': t['report_id'],
                                    'first_seen_at': t['first_seen_at'], 'source': t['source']},
                        'status_before': t['status_before'], 'response': t['response'], 'outcome': t['outcome'],
                        'note': t['note'], 'box': box, 'evidence_url': url})
                for seg_id, tasks in by_seg.items():
                    seg = ranks.get(seg_id)
                    if seg is None:
                        continue
                    groups.append({'segment': {'id': seg_id, 'name': seg['name'], 'source': seg['source'],
                                               'rank': seg['rank'], 'score': seg['score']}, 'tasks': tasks})
                groups.sort(key=lambda g: g['segment']['rank'])
                pending_new = conn.execute(
                    """SELECT count(*) FROM prio_potholes p WHERE p.retracted_at IS NULL AND p.status != 'sudah_ditangani'
                       AND NOT EXISTS (SELECT 1 FROM prio_tasks t WHERE t.cycle_id=? AND t.pothole_id=p.id)""",
                    (open_row['id'],)).fetchone()[0]
            nxt = add_months(_parse_iso(open_row['period_start']), open_row['interval_months']) if open_row \
                else self._next_start(conn, now_dt)
            history = []
            for c in conn.execute("SELECT * FROM prio_cycles WHERE state='closed' ORDER BY period_start DESC LIMIT 5"):
                counts = {r['outcome']: r['n'] for r in conn.execute(
                    'SELECT outcome, count(*) AS n FROM prio_tasks WHERE cycle_id=? GROUP BY outcome', (c['id'],))}
                history.append({'id': c['id'], 'period_start': c['period_start'], 'closed_at': c['closed_at'],
                                'trigger': c['trigger'], 'dijawab': counts.get('dijawab', 0),
                                'kedaluwarsa': counts.get('kedaluwarsa', 0)})
            return {
                'settings': settings, 'cycle': self._cycle_dict(conn, open_row) if open_row else None,
                'groups': groups, 'pending_new': pending_new,
                'next_cycle_at': _iso(nxt) if nxt else None, 'history': history,
            }

    # Data contoh untuk demo
    def seed_demo(self, now=None):
        """Menambah data contoh (source='contoh'). Ruas contoh yang sudah ada dilewati; tidak ada yang dihapus."""
        now_dt = self._now(now)
        now_iso = _iso(now_dt)
        today = now_dt.date()
        spec = [
            # nama, umur laporan (hari), umur lubang tertua, [(status, streak, jumlah)]
            ('Jl. Merdeka', [10, 25, 40, 100], 120,
             [('belum_ditangani', 1, 2), ('belum_ditangani', 2, 1), ('sedang_dikerjakan', 0, 1), ('sudah_ditangani', 0, 1)]),
            ('Jl. Ir. H. Juanda (Dago)', [5], 5, [('baru', 0, 6)]),
            ('Jl. Riau', [200, 210], 210, [('sedang_dikerjakan', 0, 4)]),
            ('Jl. Soekarno-Hatta', [15, 30, 60], 60, [('belum_ditangani', 1, 2), ('baru', 0, 1)]),
            ('Jl. Pasteur', [120], 120, [('sedang_dikerjakan', 0, 1), ('sudah_ditangani', 0, 2)]),
            ('Jl. Cihampelas', [300], 300, [('sudah_ditangani', 0, 3)]),
        ]
        prev_rank = {'Jl. Merdeka': 2, 'Jl. Ir. H. Juanda (Dago)': 4, 'Jl. Riau': 3,
                     'Jl. Soekarno-Hatta': 1, 'Jl. Pasteur': 5, 'Jl. Cihampelas': 6}
        added = []
        with self._tx() as conn:
            cycle_id = None
            for name, ages, oldest, groups in spec:
                key = 'contoh:' + normalize_road(name)
                if conn.execute('SELECT 1 FROM prio_segments WHERE norm_key=?', (key,)).fetchone():
                    continue
                seg_id = self._ensure_segment(conn, name, now_iso, 'contoh', key)
                for i, age in enumerate(ages, 1):
                    conn.execute(
                        'INSERT INTO prio_segment_reports(report_id, segment_id, observed_date, source, counted, synced_at)'
                        " VALUES (?,?,?, 'contoh', 1, ?)",
                        (f'contoh-{key[7:].replace(" ", "-")}-{i}', seg_id, str(today - timedelta(days=age)), now_iso))
                n = 0
                for status, streak, count in groups:
                    for _ in range(count):
                        n += 1
                        pid = _token()
                        conn.execute(
                            """INSERT INTO prio_potholes(id, segment_id, report_id, review_id, detection_id, label, status,
                                   unhandled_streak, first_seen_at, status_changed_at, retracted_at, source, created_at)
                               VALUES (?,?,?,NULL,NULL,?,?,?,?,?,NULL,'contoh',?)""",
                            (pid, seg_id, f'contoh-{key[7:].replace(" ", "-")}-1', f'Lubang {n} (contoh)', status, streak,
                             str(today - timedelta(days=oldest)), now_iso, now_iso))
                        self._history(conn, pid, None, 'baru', 'contoh', 'sistem', now_iso, 'data contoh untuk demo')
                        if status != 'baru':
                            self._history(conn, pid, 'baru', status, 'contoh', 'sistem', now_iso, 'data contoh untuk demo')
                added.append((name, seg_id))
            if added:
                cycle_id = self._seed_past_cycle(conn, now_dt, added, prev_rank)
        return {'segments_added': [a[0] for a in added], 'cycle_id': cycle_id}

    def _seed_past_cycle(self, conn, now_dt, added, prev_rank):
        """Satu siklus lampau yang sudah tertutup, supaya riwayat dan panah peringkat terlihat sejak awal."""
        start = now_dt - timedelta(days=60)
        cycle_id = _token()
        if conn.execute('SELECT 1 FROM prio_cycles WHERE period_start=?', (_iso(start),)).fetchone():
            return None
        conn.execute(
            'INSERT INTO prio_cycles(id, period_start, interval_months, due_at, state, trigger, created_at, closed_at)'
            " VALUES (?,?,3,?, 'closed', 'contoh', ?, ?)",
            (cycle_id, _iso(start), _iso(start + timedelta(days=30)), _iso(start), _iso(start + timedelta(days=30))))
        for name, seg_id in added:
            for p in conn.execute("SELECT * FROM prio_potholes WHERE segment_id=? AND unhandled_streak > 0", (seg_id,)):
                outcome = 'kedaluwarsa' if name == 'Jl. Soekarno-Hatta' else 'dijawab'
                conn.execute(
                    "INSERT INTO prio_tasks(id, cycle_id, pothole_id, status_before, streak_before, response, outcome,"
                    " responded_by, responded_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (_token(), cycle_id, p['id'], 'baru' if p['unhandled_streak'] == 1 else 'belum_ditangani',
                     p['unhandled_streak'] - 1, 'belum_ditangani' if outcome == 'dijawab' else None, outcome,
                     'contoh' if outcome == 'dijawab' else None, _iso(start + timedelta(days=10)) if outcome == 'dijawab' else None))
            conn.execute('INSERT INTO prio_snapshots(cycle_id, segment_id, rank, score, factors_json) VALUES (?,?,?,?,?)',
                         (cycle_id, seg_id, prev_rank.get(name, 9), 0.0, '{}'))
        return cycle_id
