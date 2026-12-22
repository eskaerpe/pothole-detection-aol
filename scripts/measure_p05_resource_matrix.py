"""Reproducible CPU-only P05 full-envelope resource matrix harness.

Measures process-tree RSS (via Linux /proc polling at 10 ms), storage usage
(private root peak/final logical file bytes, QuotaCoordinator high-water
reservation, SQLite DB + WAL bytes), separated probe/decode/publish timings,
timestamp coverage, and publication outcomes under the approved P05 envelope:
- upload <= 30,000,000 B, duration <= 60.0 s, resolution <= 1920x1080
- sampling interval 2.0 s, max_frames 35, timeout 60.0 s
- max_source_frames 3600, max_evidence_bytes 6,220,817 B, max_storage 1,000,000,000 B

Sampled Linux /proc process-tree RSS is an observation (can miss short peaks and
double-count shared pages), NOT an OS-enforced memory limit.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.auth import AuthConfig, hash_password
from app.batch_store import BatchStore
from app.contracts import AttemptProvenance, Detection
from app.main import create_app
from app.storage_quota import QuotaCoordinator, StorageRuntime
from app.video_evidence import VideoEvidenceError, process_attempt_video
from app.video_processing import VideoLimits, max_ppm_evidence_bytes
from app.worker import ProcessingConfig

MAX_UPLOAD_BYTES = 30_000_000
MAX_STORAGE_BYTES = 1_000_000_000
MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_DURATION_SECONDS = 60.0
MAX_SAMPLES = 35
INTERVAL_SECONDS = 2.0
TIMEOUT_SECONDS = 60.0
MAX_SOURCE_FRAMES = 3600
MAX_EVIDENCE_BYTES = max_ppm_evidence_bytes(MAX_WIDTH, MAX_HEIGHT)
AUTH_0081 = ROOT / 'data/dataset_1/pothole_video/test/rgb/0081.mp4'
AUTH_0081_SHA256 = '19697da49b39961dcb36d9485228b1548731ed90e8be780f41998ca775f03ef2'


class SyntheticDetector:
    simulated = True

    def __init__(self, count: int = 0):
        self.count = count

    def detect(self, image):
        if self.count <= 0:
            return []
        return [
            Detection(image.metadata, 'pothole', 0.9, (10, 10, 50, 50))
            for _ in range(self.count)
        ]


def _ffprobe_info(path: Path) -> dict:
    raw = subprocess.check_output(
        [
            'ffprobe', '-v', 'error', '-select_streams', 'v:0',
            '-show_entries', 'stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames:format=duration,size',
            '-of', 'json', str(path),
        ],
        text=True,
        timeout=60,
    )
    return json.loads(raw)


def _ffprobe_pts(path: Path) -> list[float]:
    raw = subprocess.check_output(
        [
            'ffprobe', '-v', 'error', '-select_streams', 'v:0',
            '-show_frames', '-show_entries', 'frame=pts_time',
            '-of', 'csv=p=0', str(path),
        ],
        text=True,
        timeout=60,
    )
    return [float(line.split(',')[0]) for line in raw.splitlines() if line.strip()]


def _ensure_fixture(fixtures_dir: Path, name: str) -> Path:
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    if name == 'ref_0081':
        if not AUTH_0081.is_file():
            raise FileNotFoundError(f'Missing authorized clip: {AUTH_0081}')
        with AUTH_0081.open('rb') as handle:
            digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        if digest != AUTH_0081_SHA256:
            raise AssertionError(f'Unexpected hash for {AUTH_0081}: {digest}')
        return AUTH_0081

    path = fixtures_dir / f'{name}.mp4'
    if path.is_file():
        return path

    if name == 'cfr30':
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc2=size=1920x1080:rate=30:duration=60',
                '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '38',
                '-threads', '2', '-pix_fmt', 'yuv420p', str(path),
            ],
            check=True,
            timeout=180,
        )
    elif name == 'cfr60':
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc=size=1920x1080:rate=60:duration=60',
                '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '42',
                '-threads', '2', '-pix_fmt', 'yuv420p', str(path),
            ],
            check=True,
            timeout=180,
        )
    elif name == 'vfr_nonzero':
        # 55 s @ 2 fps keeping 3 of 4 frames -> intervals alternate 0.5 s / 1.0 s (VFR),
        # shifted +5.0 s so pts[0] >= 5.0 s and last PTS ~59.5 s within 60 s duration limit.
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc=size=1920x1080:rate=2:duration=55',
                '-vf', "select='not(eq(mod(n,4),2))',setpts=PTS+5/TB",
                '-vsync', 'vfr', '-c:v', 'libx264', '-preset', 'ultrafast',
                '-crf', '38', '-threads', '2', '-pix_fmt', 'yuv420p', str(path),
            ],
            check=True,
            timeout=120,
        )
    elif name == 'vfr_gap':
        # 55 s @ 2 fps dropping a 6 s window (frames 40..51) -> guaranteed missed bin > 2.0 s.
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc=size=1920x1080:rate=2:duration=55',
                '-vf', "select='not(between(n,40,51))',setpts=PTS+1/TB",
                '-vsync', 'vfr', '-c:v', 'libx264', '-preset', 'ultrafast',
                '-crf', '38', '-threads', '2', '-pix_fmt', 'yuv420p', str(path),
            ],
            check=True,
            timeout=120,
        )
    elif name == 'source_cap_3601':
        # 61 fps for 3601 frames (~59.033 s <= 60 s duration) to hit max_source_frames=3600 exact boundary.
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc=size=1920x1080:rate=61:duration=60',
                '-frames:v', '3601', '-c:v', 'libx264', '-preset', 'ultrafast',
                '-crf', '42', '-threads', '2', '-pix_fmt', 'yuv420p', str(path),
            ],
            check=True,
            timeout=180,
        )
    elif name == 'corrupt_faststart_truncated':
        faststart = fixtures_dir / 'cfr30_faststart_tmp.mp4'
        base = _ensure_fixture(fixtures_dir, 'cfr30')
        subprocess.run(
            [
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
                '-i', str(base), '-c', 'copy', '-movflags', '+faststart',
                str(faststart),
            ],
            check=True,
            timeout=120,
        )
        raw = faststart.read_bytes()
        path.write_bytes(raw[:len(raw) // 2])
        faststart.unlink(missing_ok=True)
    else:
        raise ValueError(f'Unknown fixture: {name}')
    return path


def _sample_proc_tree_rss(root_pid: int) -> tuple[int, list[str]]:
    page_size = os.sysconf('SC_PAGE_SIZE')
    procs: dict[int, tuple[int, int, int, str]] = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / 'stat').read_text()
            rparen = stat_text.rfind(')')
            comm = stat_text[stat_text.find('(') + 1:rparen]
            fields = stat_text[rparen + 2:].split()
            ppid = int(fields[1])
            pgrp = int(fields[2])
            rss_pages = int((entry / 'statm').read_text().split()[1])
            procs[pid] = (ppid, pgrp, rss_pages * page_size, comm)
        except (OSError, ValueError, IndexError):
            continue

    selected = set()
    if root_pid in procs:
        selected.add(root_pid)
    for pid, (_ppid, pgrp, _rss, _comm) in procs.items():
        if pgrp == root_pid:
            selected.add(pid)
    changed = True
    while changed:
        changed = False
        for pid, (ppid, _pgrp, _rss, _comm) in procs.items():
            if pid not in selected and ppid in selected:
                selected.add(pid)
                changed = True

    total_rss = sum(procs[pid][2] for pid in selected if pid in procs)
    comms = sorted({procs[pid][3] for pid in selected if pid in procs})
    return total_rss, comms


def _dir_usage(root: Path) -> tuple[int, int, int]:
    total = 0
    count = 0
    incoming = 0
    if not root.exists():
        return 0, 0, 0
    for entry in os.scandir(root):
        try:
            st = entry.stat(follow_symlinks=False)
            if entry.is_file(follow_symlinks=False):
                total += st.st_size
                count += 1
                if entry.name.startswith('.incoming-'):
                    incoming += st.st_size
        except OSError:
            continue
    return total, count, incoming


def _db_usage(db_path: Path) -> int:
    total = 0
    for suffix in ('', '-wal', '-shm'):
        p = Path(str(db_path) + suffix)
        if p.exists():
            total += p.stat().st_size
    return total


def _instrument_timings(timings: dict):
    import app.video_processing as vp

    orig_probe_snapshot = vp._probe_snapshot
    orig_run_bounded = vp._run_bounded
    orig_stream_selected = vp._stream_selected
    orig_publish = BatchStore.publish_verified_attempt
    orig_reserve = QuotaCoordinator.reserve

    def timed_probe_snapshot(*args, **kwargs):
        t0 = time.monotonic()
        try:
            return orig_probe_snapshot(*args, **kwargs)
        finally:
            timings['probe_metadata_s'] += time.monotonic() - t0

    def timed_run_bounded(args, *rest, **kwargs):
        t0 = time.monotonic()
        try:
            return orig_run_bounded(args, *rest, **kwargs)
        finally:
            if args and 'pts_time' in ' '.join(str(x) for x in args):
                timings['probe_pts_s'] += time.monotonic() - t0

    def timed_stream_selected(*args, **kwargs):
        t0 = time.monotonic()
        try:
            return orig_stream_selected(*args, **kwargs)
        finally:
            timings['decode_detect_save_s'] += time.monotonic() - t0

    def timed_publish(self, *args, **kwargs):
        t0 = time.monotonic()
        try:
            return orig_publish(self, *args, **kwargs)
        finally:
            timings['publish_s'] += time.monotonic() - t0

    @contextmanager
    def tracked_reserve(self, size):
        with orig_reserve(self, size) as fd:
            with self._lock:
                timings['peak_reserved_bytes'] = max(
                    timings['peak_reserved_bytes'], self._reserved
                )
            yield fd

    vp._probe_snapshot = timed_probe_snapshot
    vp._run_bounded = timed_run_bounded
    vp._stream_selected = timed_stream_selected
    BatchStore.publish_verified_attempt = timed_publish
    QuotaCoordinator.reserve = tracked_reserve


def _insert_report(store: BatchStore, report_id: str, key: str, size_bytes: int):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO reports(id, road_location, observed_date, received_at, video_storage_key, size_bytes, created_at) "
            "VALUES (?, 'Road Matrix', '2026-11-30', '2026-11-30T00:00:00Z', ?, ?, '2026-11-30T00:00:00Z')",
            (report_id, key, size_bytes),
        )
        conn.execute('INSERT INTO report_consents(report_id, consent) VALUES (?, 1)', (report_id,))


def _run_case_worker(case_name: str, fixtures_dir: Path, case_dir: Path) -> dict:
    case_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_dir = case_dir / 'private'
    private_dir.mkdir(mode=0o700, exist_ok=True)
    db_path = case_dir / 'db.sqlite'

    timings = {
        'probe_metadata_s': 0.0,
        'probe_pts_s': 0.0,
        'decode_detect_save_s': 0.0,
        'publish_s': 0.0,
        'peak_reserved_bytes': 0,
    }
    _instrument_timings(timings)

    stop_watch = threading.Event()
    storage_stats = {'peak_private_bytes': 0, 'peak_file_count': 0, 'peak_incoming_bytes': 0}

    def watch_storage():
        while not stop_watch.is_set():
            used, count, inc = _dir_usage(private_dir)
            storage_stats['peak_private_bytes'] = max(storage_stats['peak_private_bytes'], used)
            storage_stats['peak_file_count'] = max(storage_stats['peak_file_count'], count)
            storage_stats['peak_incoming_bytes'] = max(storage_stats['peak_incoming_bytes'], inc)
            stop_watch.wait(0.05)

    watcher = threading.Thread(target=watch_storage, daemon=True)
    watcher.start()

    try:
        if case_name == 'concurrent_upload_and_attempt':
            return _run_concurrent_case(case_dir, fixtures_dir, private_dir, db_path, timings, storage_stats)

        fixture_map = {
            'ref_0081_short': 'ref_0081',
            'cfr30_empty': 'cfr30',
            'cfr30_dense': 'cfr30',
            'cfr60_ceiling_empty': 'cfr60',
            'vfr_nonzero_valid': 'vfr_nonzero',
            'vfr_gap_incomplete': 'vfr_gap',
            'source_cap_3601': 'source_cap_3601',
            'sample_cap_exceeded': 'cfr30',
            'decode_timeout_1080p': 'cfr30',
            'corrupt_truncated_1080p': 'cfr30',
            'near_quota_1gb': 'cfr30',
        }
        fixture = _ensure_fixture(fixtures_dir, fixture_map[case_name])
        fixture_size = fixture.stat().st_size

        extra = {}
        if case_name in ('vfr_nonzero_valid', 'vfr_gap_incomplete'):
            pts = _ffprobe_pts(fixture)
            deltas_ms = [round((b - a) * 1000.0, 3) for a, b in zip(pts, pts[1:])]
            extra['first_source_timestamp_ms'] = round(pts[0] * 1000.0, 3)
            extra['min_pts_delta_ms'] = min(deltas_ms)
            extra['max_pts_delta_ms'] = max(deltas_ms)
        if case_name == 'corrupt_truncated_1080p':
            trunc_fixture = _ensure_fixture(fixtures_dir, 'corrupt_faststart_truncated')
            with StorageRuntime(
                case_dir / 'upload_reject_root' if (case_dir / 'upload_reject_root').mkdir(mode=0o700, exist_ok=True) or True else case_dir,
                max_storage_bytes=MAX_STORAGE_BYTES, max_entries=1000,
                max_upload_bytes=MAX_UPLOAD_BYTES, max_evidence_bytes=MAX_EVIDENCE_BYTES,
            ) as reject_rt:
                from app.private_upload import UploadRejected
                with trunc_fixture.open('rb') as th:
                    try:
                        reject_rt.upload.save(th, lambda _ref: None)
                    except UploadRejected as exc:
                        extra['upload_rejected_truncated'] = str(exc)
        if case_name == 'near_quota_1gb':
            # Part A: 960,000,000 B existing usage -> HTTP POST /reports (reserving 2*30MB) rejects 503.
            from fastapi.testclient import TestClient
            part_a_root = case_dir / 'part_a_private'
            part_a_root.mkdir(mode=0o700, exist_ok=True)
            spacer_a = part_a_root / ('a' * 64)
            fd_a = os.open(spacer_a, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.ftruncate(fd_a, 960_000_000)
            finally:
                os.close(fd_a)
            auth_cfg = AuthConfig(hash_password('pw'), secure_cookie=False)
            app_a = create_app(case_dir / 'part_a.sqlite', part_a_root, auth_cfg)
            with TestClient(app_a) as client:
                r = client.post(
                    '/reports',
                    headers={
                        'X-Road-Location': 'Near Quota',
                        'X-Observed-Date': '2026-11-30',
                        'X-Consent': 'true',
                        'Content-Type': 'video/mp4',
                    },
                    content=b'\x00' * 1024,
                )
                extra['near_full_http_upload_status'] = r.status_code

            # Part B: 880,000,000 B sparse regular file in 1,000,000,000 B quota -> upload (~29.3 MB) fits,
            # leaving ~90.6 MB (< 186.6 MB required by 30 1080p PPM files), so worker hits QuotaUnavailable.
            spacer = private_dir / ('b' * 64)
            fd_b = os.open(spacer, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.ftruncate(fd_b, 880_000_000)
            finally:
                os.close(fd_b)

        store = BatchStore(db_path)
        store.initialize()
        limits = VideoLimits(
            MAX_UPLOAD_BYTES, MAX_DURATION_SECONDS, MAX_WIDTH, MAX_HEIGHT,
            MAX_SAMPLES, 1, 0.5 if case_name == 'decode_timeout_1080p' else TIMEOUT_SECONDS,
        )
        interval = 1.0 if case_name == 'sample_cap_exceeded' else INTERVAL_SECONDS
        det_count = 100 if case_name == 'cfr30_dense' else (0 if case_name in ('cfr30_empty', 'cfr60_ceiling_empty') else 1)
        detector = SyntheticDetector(det_count)

        with StorageRuntime(
            private_dir, max_storage_bytes=MAX_STORAGE_BYTES, max_entries=100_000,
            max_upload_bytes=MAX_UPLOAD_BYTES, max_evidence_bytes=MAX_EVIDENCE_BYTES,
        ) as runtime:
            with fixture.open('rb') as handle:
                upload_key = runtime.upload.save(handle, lambda ref: _insert_report(store, 'r1', ref, fixture_size))
            if case_name == 'corrupt_truncated_1080p':
                # Simulate post-upload media truncation/corruption before worker decode.
                target_file = private_dir / upload_key
                os.chmod(target_file, 0o600)
                with target_file.open('r+b') as tf:
                    tf.truncate(max(128, target_file.stat().st_size // 2))
            store.select('r1')
            store.start_batch('b1')
            store.acquire_worker_lease('w1', 'tok-1', ttl_seconds=120.0)
            prov = AttemptProvenance(
                'r1', 'b1', 'a1', 'simulated-fixture', 'simulated-none',
                'matrix-v1', 'synthetic', f'time-{interval}s',
            )
            store.claim_next_attempt('b1', 'w1', 'tok-1', lambda _b, _r: prov, ttl_seconds=120.0)

            error_msg = None
            result = None
            partial_count = 0
            attempt_t0 = time.monotonic()
            try:
                result = process_attempt_video(
                    store, runtime, 'a1', 'w1', limits, interval, MAX_SOURCE_FRAMES,
                    detector, 0.5, lease_token='tok-1',
                )
            except VideoEvidenceError as exc:
                error_msg = str(exc)
                partial_count = len(exc.partial_frames)
            attempt_elapsed = time.monotonic() - attempt_t0

            final_used, final_count, _ = _dir_usage(private_dir)
            storage_stats['peak_private_bytes'] = max(storage_stats['peak_private_bytes'], final_used)
            storage_stats['peak_file_count'] = max(storage_stats['peak_file_count'], final_count)

            report = store.get_report_results('r1')
            attempt_row = report['attempts'][0]
            evidence_frames = attempt_row['evidence_frames']
            evidence_bytes = 0
            max_single_evidence_bytes = 0
            for ev in evidence_frames:
                ev_path = private_dir / ev['evidence_ref']
                if ev_path.is_file():
                    sz = ev_path.stat().st_size
                    evidence_bytes += sz
                    max_single_evidence_bytes = max(max_single_evidence_bytes, sz)

            return {
                'case': case_name,
                'fixture': fixture.name,
                'fixture_bytes': fixture_size,
                'upload_key_exists': (private_dir / upload_key).is_file(),
                'attempt_status': attempt_row['status'],
                'attempt_error': attempt_row['error'],
                'exception_message': error_msg,
                'partial_frames': partial_count,
                'published_current_result': report['current_result'] is not None,
                'detection_count': len(attempt_row['detections']),
                'evidence_count': len(evidence_frames),
                'evidence_bytes': evidence_bytes,
                'max_single_evidence_bytes': max_single_evidence_bytes,
                'coverage': attempt_row['coverage'],
                'attempt_elapsed_s': round(attempt_elapsed, 4),
                'probe_metadata_s': round(timings['probe_metadata_s'], 4),
                'probe_pts_s': round(timings['probe_pts_s'], 4),
                'decode_detect_save_s': round(timings['decode_detect_save_s'], 4),
                'publish_s': round(timings['publish_s'], 4),
                'peak_reserved_bytes': timings['peak_reserved_bytes'],
                'peak_private_bytes': storage_stats['peak_private_bytes'],
                'final_private_bytes': final_used,
                'final_private_file_count': final_count,
                'db_total_bytes': _db_usage(db_path),
                'extra': extra,
            }
    finally:
        stop_watch.set()
        watcher.join(timeout=2)


def _run_concurrent_case(case_dir: Path, fixtures_dir: Path, private_dir: Path,
                         db_path: Path, timings: dict, storage_stats: dict) -> dict:
    from fastapi.testclient import TestClient

    fixture = _ensure_fixture(fixtures_dir, 'cfr30')
    payload = fixture.read_bytes()
    auth_cfg = AuthConfig(hash_password('admin-pw'), secure_cookie=False, session_seconds=300)
    cfg = ProcessingConfig(
        limits=VideoLimits(MAX_UPLOAD_BYTES, MAX_DURATION_SECONDS, MAX_WIDTH, MAX_HEIGHT, MAX_SAMPLES, 1, TIMEOUT_SECONDS),
        interval_seconds=INTERVAL_SECONDS,
        max_source_frames=MAX_SOURCE_FRAMES,
        threshold=0.5,
        model_id='simulated-fixture',
        weights_id='simulated-none',
        config_id='matrix-concurrent-v1',
        dataset_id='synthetic',
        sampling_policy='time-2.0s',
        lease_ttl_seconds=30.0,
    )
    app = create_app(
        db_path, private_dir, auth_cfg,
        max_upload_bytes=MAX_UPLOAD_BYTES, max_active_uploads=2,
        max_storage_bytes=MAX_STORAGE_BYTES, max_storage_entries=100_000,
        max_evidence_bytes=MAX_EVIDENCE_BYTES,
        detector_adapter=SyntheticDetector(1), processing_config=cfg,
        worker_shutdown_timeout=30.0,
    )
    headers = {
        'X-Road-Location': 'Concurrent Street',
        'X-Observed-Date': '2026-11-30',
        'X-Consent': 'true',
        'Content-Type': 'video/mp4',
    }
    t0 = time.monotonic()
    with TestClient(app) as client:
        r_init = client.post('/reports', headers=headers, content=payload)
        assert r_init.status_code == 201, r_init.text
        rid = r_init.json()['id']
        login = client.post('/auth/login', json={'password': 'admin-pw'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        csrf = {'X-CSRF-Token': login.json()['csrf_token']}
        assert client.post(f'/admin/reports/{rid}/select', headers=csrf).status_code == 200
        batch_res = client.post('/admin/batches/start', headers=csrf)
        assert batch_res.status_code == 201, batch_res.text
        bid = batch_res.json()['batch_id']

        # While the active 60 s 1080p worker attempt is decoding, perform 3 concurrent uploads
        # (2 active slots allowed -> verify at least 2 succeed and a 3rd overlapping request returns 503).
        entered_slot = threading.Barrier(2, timeout=15)
        hold_slot = threading.Event()
        orig_save = app.state.storage_runtime.upload.save_reserved

        def paused_save(*args, **kwargs):
            if not hold_slot.is_set():
                try:
                    entered_slot.wait()
                except threading.BrokenBarrierError:
                    pass
                hold_slot.wait(5)
            return orig_save(*args, **kwargs)

        app.state.storage_runtime.upload.save_reserved = paused_save

        upload_statuses = []
        upload_lock = threading.Lock()

        def do_upload(idx: int):
            resp = client.post('/reports', headers=headers, content=payload)
            with upload_lock:
                upload_statuses.append((idx, resp.status_code))

        t1 = threading.Thread(target=do_upload, args=(1,))
        t2 = threading.Thread(target=do_upload, args=(2,))
        t1.start()
        t2.start()
        # Wait until both concurrent upload slots are actively inside save_reserved, then fire slot #3.
        deadline_b = time.monotonic() + 10
        while app.state.storage_runtime.quota._reserved < 4 * MAX_UPLOAD_BYTES and time.monotonic() < deadline_b:
            time.sleep(0.01)
        resp3 = client.post('/reports', headers=headers, content=payload[:1024])
        hold_slot.set()
        t1.join(30)
        t2.join(30)

        deadline = time.monotonic() + 70
        batch_state = None
        while time.monotonic() < deadline:
            batch_state = client.get(f'/admin/batches/{bid}').json()
            if batch_state['counts']['succeeded'] == 1 and not batch_state['active']:
                break
            time.sleep(0.1)
        assert batch_state is not None and batch_state['counts']['succeeded'] == 1, batch_state
        res = client.get(f'/admin/reports/{rid}/results').json()

    wall_s = time.monotonic() - t0
    final_used, final_count, _ = _dir_usage(private_dir)
    storage_stats['peak_private_bytes'] = max(storage_stats['peak_private_bytes'], final_used)
    storage_stats['peak_file_count'] = max(storage_stats['peak_file_count'], final_count)
    att = res['attempts'][0]
    ev_bytes = sum((private_dir / e['evidence_ref']).stat().st_size for e in att['evidence_frames'])
    return {
        'case': 'concurrent_upload_and_attempt',
        'fixture': fixture.name,
        'fixture_bytes': len(payload),
        'attempt_status': att['status'],
        'published_current_result': res['current_result'] is not None,
        'detection_count': len(att['detections']),
        'evidence_count': len(att['evidence_frames']),
        'evidence_bytes': ev_bytes,
        'coverage': att['coverage'],
        'attempt_elapsed_s': round(wall_s, 4),
        'probe_metadata_s': round(timings['probe_metadata_s'], 4),
        'probe_pts_s': round(timings['probe_pts_s'], 4),
        'decode_detect_save_s': round(timings['decode_detect_save_s'], 4),
        'publish_s': round(timings['publish_s'], 4),
        'peak_reserved_bytes': timings['peak_reserved_bytes'],
        'peak_private_bytes': storage_stats['peak_private_bytes'],
        'peak_incoming_bytes': storage_stats['peak_incoming_bytes'],
        'final_private_bytes': final_used,
        'final_private_file_count': final_count,
        'db_total_bytes': _db_usage(db_path),
        'extra': {
            'parallel_upload_statuses': sorted(upload_statuses),
            'third_overlapping_upload_status': resp3.status_code,
        },
    }


def run_isolated_case(case_name: str, fixtures_dir: Path, work_dir: Path) -> dict:
    case_dir = work_dir / f'case_{case_name}_{secrets.token_hex(4)}'
    env = dict(os.environ)
    env['CUDA_VISIBLE_DEVICES'] = ''
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    t0 = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), '--worker-case', case_name,
         '--fixtures-dir', str(fixtures_dir), '--case-dir', str(case_dir)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    peak_rss = 0
    seen_comms: set[str] = set()
    try:
        while proc.poll() is None:
            rss, comms = _sample_proc_tree_rss(proc.pid)
            peak_rss = max(peak_rss, rss)
            seen_comms.update(comms)
            if time.monotonic() - t0 > 120.0:
                raise TimeoutError(f'Case {case_name} exceeded 120s watchdog')
            time.sleep(0.01)
        stdout, stderr = proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, 9)
            proc.communicate()

    if proc.returncode != 0:
        raise RuntimeError(f'Case {case_name} failed (exit {proc.returncode}): {stderr}\n{stdout}')
    data = json.loads(stdout)
    data['wall_elapsed_s'] = round(time.monotonic() - t0, 4)
    data['peak_sampled_rss_bytes'] = peak_rss
    data['observed_process_comms'] = sorted(seen_comms)
    return data


ALL_CASES = [
    'ref_0081_short',
    'cfr30_empty',
    'cfr30_dense',
    'cfr60_ceiling_empty',
    'vfr_nonzero_valid',
    'vfr_gap_incomplete',
    'source_cap_3601',
    'sample_cap_exceeded',
    'decode_timeout_1080p',
    'corrupt_truncated_1080p',
    'near_quota_1gb',
    'concurrent_upload_and_attempt',
]


def main():
    parser = argparse.ArgumentParser(description='Run P05 CPU resource matrix')
    parser.add_argument('--worker-case', help=argparse.SUPPRESS)
    parser.add_argument('--fixtures-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--case-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--cases', nargs='+', default=['all'])
    parser.add_argument('--work-dir', type=Path, default=None)
    parser.add_argument('--keep-work-dir', action='store_true')
    parser.add_argument('--out-json', type=Path, default=None)
    args = parser.parse_args()

    if args.worker_case:
        out = _run_case_worker(args.worker_case, args.fixtures_dir, args.case_dir)
        print(json.dumps(out))
        return

    cases = ALL_CASES if args.cases == ['all'] else args.cases
    if args.work_dir is not None:
        args.work_dir.mkdir(parents=True, exist_ok=True)
        temp_ctx = None
        work_dir = args.work_dir
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix='p05-matrix-')
        work_dir = Path(temp_ctx.name)

    try:
        fixtures_dir = work_dir / 'fixtures'
        # Pre-generate needed synthetic fixtures before timing isolated workers so
        # fixture encoding time is excluded from attempt measurements.
        pregen = {
            'cfr30_empty': ['cfr30'],
            'cfr30_dense': ['cfr30'],
            'cfr60_ceiling_empty': ['cfr60'],
            'vfr_nonzero_valid': ['vfr_nonzero'],
            'vfr_gap_incomplete': ['vfr_gap'],
            'source_cap_3601': ['source_cap_3601'],
            'sample_cap_exceeded': ['cfr30'],
            'decode_timeout_1080p': ['cfr30'],
            'corrupt_truncated_1080p': ['corrupt_faststart_truncated'],
            'near_quota_1gb': ['cfr30'],
            'concurrent_upload_and_attempt': ['cfr30'],
            'ref_0081_short': ['ref_0081'],
        }
        fixture_meta = {}
        for c in cases:
            for fname in pregen[c]:
                if fname not in fixture_meta:
                    fpath = _ensure_fixture(fixtures_dir, fname)
                    try:
                        info = _ffprobe_info(fpath)
                        fixture_meta[fname] = {
                            'bytes': fpath.stat().st_size,
                            'stream': info['streams'][0],
                            'duration': info['format']['duration'],
                        }
                    except subprocess.CalledProcessError:
                        fixture_meta[fname] = {
                            'bytes': fpath.stat().st_size,
                            'probe_error': True,
                        }

        results = [run_isolated_case(case, fixtures_dir, work_dir) for case in cases]
        payload = {'fixture_metadata': fixture_meta, 'results': results}
        text = json.dumps(payload, indent=2)
        if args.out_json is not None:
            args.out_json.write_text(text + '\n', encoding='utf-8')
        print(text)
    finally:
        if temp_ctx is not None and not args.keep_work_dir:
            temp_ctx.cleanup()


if __name__ == '__main__':
    main()
