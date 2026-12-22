"""Reproducible headless Chromium E2E runner for P07 UI, API, and persistence."""
from __future__ import annotations

import json
import math
from contextlib import ExitStack
from contextvars import ContextVar
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.auth import AuthConfig, hash_password
from app.contracts import Detection
from app.video_processing import VideoLimits
from app.worker import ProcessingConfig


def _new_listener():
    sock = socket.socket()
    try:
        sock.bind(('127.0.0.1', 0))
        sock.listen(128)
        return sock
    except BaseException:
        sock.close()
        raise


def _find_node() -> str:
    nvm_nodes = sorted(
        Path.home().glob('.nvm/versions/node/v2[2-9]*/bin/node'),
        reverse=True,
    )
    for path in nvm_nodes:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return shutil.which('node') or 'node'


def _find_chromium() -> str:
    candidates = sorted(
        Path.home().glob('.cache/ms-playwright/chromium*/chrome-linux*/chrome')
    ) + sorted(
        Path.home().glob('.cache/ms-playwright/chromium_headless_shell*/chrome-headless-shell-linux*/chrome-headless-shell')
    )
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise FileNotFoundError('No headless Chromium binary found in ~/.cache/ms-playwright')


def _new_run_dir(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix='p07-browser-', dir=base))


def _preflight(out_dir: Path) -> dict:
    manifest = {'executables': {}, 'versions': {}, 'status': 'preflight'}
    path = out_dir / 'manifest.json'
    def save():
        path.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    save()
    try:
        executables = {'python': sys.executable, 'ffmpeg': 'ffmpeg',
                       'node': _find_node(), 'chromium': _find_chromium()}
        manifest['executables'] = executables
        for name, executable in executables.items():
            option = '-version' if name == 'ffmpeg' else '--version'
            result = subprocess.run([executable, option], check=True, timeout=15,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            manifest['versions'][name] = result.stdout.splitlines()[0].strip()
            save()
        manifest['status'] = 'ready'
    except Exception as exc:
        manifest['status'] = 'failed'
        manifest['error'] = str(exc)
        save()
        raise
    save()
    return manifest


_qa_attempt = ContextVar('p07_qa_attempt', default=None)


def _bind_qa_attempt_context():
    import app.worker as worker
    process = worker.process_attempt_video

    def bound(store, runtime, attempt_id, *args, **kwargs):
        token = _qa_attempt.set(attempt_id)
        try:
            return process(store, runtime, attempt_id, *args, **kwargs)
        finally:
            _qa_attempt.reset(token)

    worker.process_attempt_video = bound


class _QaFixtureDetector:
    simulated = True

    def __init__(self, db_path: str):
        self.db_path = db_path

    def detect(self, image):
        import sqlite3
        attempt_id = _qa_attempt.get()
        if attempt_id is None:
            raise RuntimeError('fixture detector requires an attempt context')
        with sqlite3.connect(self.db_path, timeout=5) as conn:
            row = conn.execute(
                """SELECT r.road_location, EXISTS (
                       SELECT 1 FROM attempts prior
                       WHERE prior.report_id = a.report_id AND prior.status = 'failed'
                         AND prior.id != a.id
                   )
                   FROM attempts a JOIN reports r ON r.id = a.report_id
                   WHERE a.id = ? AND a.status = 'processing'""", (attempt_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError('fixture detector attempt is not processing')
        road, previously_failed = row
        if road == 'Jalan Kosong':
            return []
        if road == 'Jalan Gagal' and not previously_failed:
            raise RuntimeError('injected transient failure for Jalan Gagal')
        if road == 'Jalan Gagal':
            return []
        return [
            Detection(image.metadata, 'pothole', 0.92, (2, 2, 12, 12)),
            Detection(image.metadata, 'pothole', 0.58, (15, 5, 29, 21)),
        ]


def _serve(fd: int, db_path: str, storage_path: str, password_hash: str):
    import uvicorn
    from app.main import create_app

    _bind_qa_attempt_context()
    cfg = ProcessingConfig(
        limits=VideoLimits(1_000_000, 15.0, 64, 64, 10, 1, 15.0),
        interval_seconds=5.0,
        max_source_frames=10,
        threshold=0.5,
        model_id='simulated-fixture',
        weights_id='simulated-none',
        config_id='p07-e2e-v1',
        dataset_id='none',
        sampling_policy='time-5.0s',
        auto_close_all_succeeded=False,
    )
    app = create_app(
        db_path,
        storage_path,
        AuthConfig(password_hash, secure_cookie=False),
        max_upload_bytes=1_000_000,
        max_storage_bytes=10_000_000,
        detector_adapter=_QaFixtureDetector(db_path),
        processing_config=cfg,
    )
    with socket.socket(fileno=fd) as listener:
        uvicorn.Server(uvicorn.Config(app, log_level='warning')).run(sockets=[listener])


def _start_server(listener, db_path: Path, storage_path: Path, pw_hash: str, env: dict[str, str], log):
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()),
         '--serve', str(listener.fileno()), str(db_path), str(storage_path), pw_hash],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, text=True,
        pass_fds=(listener.fileno(),),
    )


def _wait_cdp(profile: Path, process, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = process.poll()
        if status is not None:
            raise RuntimeError(f'Owned Chromium exited before CDP readiness (return code {status}; profile {profile})')
        try:
            lines = (profile / 'DevToolsActivePort').read_text(encoding='utf-8').splitlines()
            port = int(lines[0])
            path = lines[1]
            if not 0 < port < 65536 or not path.startswith('/devtools/browser/'):
                raise ValueError('invalid DevTools endpoint')
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/version', timeout=1) as response:
                info = json.load(response)
            if info.get('webSocketDebuggerUrl') == f'ws://127.0.0.1:{port}{path}':
                status = process.poll()
                if status is not None:
                    raise RuntimeError(f'Owned Chromium exited before CDP readiness (return code {status}; profile {profile})')
                return port
        except (OSError, ValueError, IndexError, KeyError):
            pass
        time.sleep(0.1)
    raise TimeoutError('Chromium CDP did not become ready')


def _wait_health(app_port: int, timeout: float = 15.0, process=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError('Owned server exited before readiness')
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{app_port}/health', timeout=1) as r:
                if r.status == 200:
                    if process is not None and process.poll() is not None:
                        raise RuntimeError('Owned server exited before readiness')
                    return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError('Uvicorn server did not become ready')


def _stop_process(proc):
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _validate_summary(stdout, restarted):
    summary = json.loads(stdout)
    if not isinstance(summary, dict) or summary.get('e2e_ok') is not True or summary.get('restart_persistence_verified') is not True or not restarted:
        raise ValueError('E2E summary did not verify success and backend restart persistence')
    def strings(name):
        value = summary.get(name)
        return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x.strip() for x in value)

    samples = summary.get('contrast_samples')
    failures = summary.get('contrast_failures')
    ratio = summary.get('min_contrast_ratio')
    taps = summary.get('tap_target_audit_390_checked')
    if not (strings('screenshots') and strings('states_scanned') and strings('click_through_log')
            and type(samples) is int and samples > 0
            and type(failures) is int and failures == 0
            and type(ratio) in (int, float) and math.isfinite(ratio) and ratio > 0
            and summary.get('viewports_checked_no_overflow') == [320, 390, 768, 1440]
            and type(taps) is int and taps >= 5
            and summary.get('reduced_motion_transition_duration') in ('0s', '0.01ms', '1e-05s')):
        raise ValueError('E2E summary missing or invalid assertion evidence')
    return summary


def main():
    if '--serve' in sys.argv:
        idx = sys.argv.index('--serve')
        _serve(int(sys.argv[idx + 1]), sys.argv[idx + 2], sys.argv[idx + 3], sys.argv[idx + 4])
        return

    out_dir = _new_run_dir(Path(os.environ.get('P07_QA_DIR', '/home/eska/output/p07-closure')))
    print(f'P07 QA artifacts: {out_dir}', flush=True)
    (out_dir / 'summary.json').write_text(json.dumps({'e2e_ok': False}) + '\n', encoding='utf-8')
    shot_dir = out_dir / 'screenshots'
    manifest = _preflight(out_dir)
    chrome_bin = manifest['executables']['chromium']

    with ExitStack() as stack:
        server_log = stack.enter_context((out_dir / 'server.log').open('w+', encoding='utf-8'))
        chrome_log = stack.enter_context((out_dir / 'chromium.log').open('w+', encoding='utf-8'))
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix='p07-qa-run-'))
        tmp_path = Path(tmp)
        clip = tmp_path / 'sample.mp4'
        subprocess.run(
            ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
             'testsrc=size=32x24:rate=1:duration=10', '-c:v', 'libx264',
             '-threads', '1', '-pix_fmt', 'yuv420p', str(clip)],
            check=True,
            timeout=20,
        )
        db_path = tmp_path / 'db.sqlite'
        storage_path = tmp_path / 'private'
        storage_path.mkdir(mode=0o700)
        control_dir = tmp_path / 'control'
        control_dir.mkdir()
        admin_pw = 'p07-qa-secret'
        pw_hash = hash_password(admin_pw)

        listener = stack.enter_context(_new_listener())
        app_port = listener.getsockname()[1]
        chrome_profile = tmp_path / 'chrome-profile'
        chrome_profile.mkdir()

        env = {k: v for k, v in os.environ.items() if not k.startswith('POTHOLE_')}
        env['CUDA_VISIBLE_DEVICES'] = ''
        env['PYTHONDONTWRITEBYTECODE'] = '1'

        server = chrome = e2e = None
        try:
            server = _start_server(listener, db_path, storage_path, pw_hash, env, server_log)
            chrome = subprocess.Popen(
                [chrome_bin, '--headless', '--no-sandbox', '--disable-gpu',
                 '--remote-debugging-port=0',
                 f'--user-data-dir={chrome_profile}', 'about:blank'],
                stdout=chrome_log, stderr=subprocess.STDOUT,
            )
            _wait_health(app_port, timeout=15.0, process=server)
            cdp_port = _wait_cdp(chrome_profile, chrome)

            with (out_dir / 'e2e.stdout.log').open('w+', encoding='utf-8') as stdout_file, (out_dir / 'e2e.stderr.log').open('w+', encoding='utf-8') as stderr_file:
                e2e = subprocess.Popen(
                    [manifest['executables']['node'], str(ROOT / 'tests/p07_browser_e2e.mjs'),
                     f'http://127.0.0.1:{cdp_port}', f'http://127.0.0.1:{app_port}',
                     str(clip), str(shot_dir), admin_pw, str(control_dir)],
                    cwd=ROOT, stdout=stdout_file, stderr=stderr_file, text=True,
                )
                restarted = False
                e2e_deadline = time.monotonic() + 150.0
                while e2e.poll() is None:
                    if chrome.poll() is not None:
                        raise RuntimeError('Owned Chromium exited during E2E')
                    if server.poll() is not None:
                        raise RuntimeError('Owned server exited during E2E')
                    if time.monotonic() > e2e_deadline:
                        raise TimeoutError('E2E script timed out')
                    if not restarted and (control_dir / 'PHASE1_READY_FOR_RESTART').exists():
                        _stop_process(server)
                        server = None
                        server = _start_server(listener, db_path, storage_path, pw_hash, env, server_log)
                        _wait_health(app_port, timeout=15.0, process=server)
                        (control_dir / 'SERVER_RESTARTED').write_text(
                            json.dumps({'port': app_port, 'restarted': True}), encoding='utf-8')
                        restarted = True
                    time.sleep(0.05)
                e2e.wait(timeout=5)
                stdout_file.seek(0)
                stderr_file.seek(0)
                stdout, stderr = stdout_file.read(), stderr_file.read()
                if e2e.returncode != 0:
                    raise RuntimeError(f'E2E failed ({e2e.returncode}):\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}')
                _validate_summary(stdout, restarted)
                print(stdout.strip())
                (out_dir / 'summary.json').write_text(stdout.strip() + '\n', encoding='utf-8')
        finally:
            try:
                _stop_process(e2e)
            finally:
                try:
                    _stop_process(chrome)
                finally:
                    _stop_process(server)


if __name__ == '__main__':
    main()
