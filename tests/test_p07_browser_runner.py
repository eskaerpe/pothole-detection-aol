import json
import socket
import subprocess
import sys

import pytest

from scripts import run_p07_browser_qa as runner


def test_listener_remains_reserved_across_child_restart():
    with runner._new_listener() as listener:
        address = listener.getsockname()
        code = 'import socket,sys; s=socket.socket(fileno=int(sys.argv[1])); print(s.getsockname()[1], flush=True)'
        for _ in range(2):
            child = subprocess.run([sys.executable, '-c', code, str(listener.fileno())],
                                   pass_fds=(listener.fileno(),), capture_output=True, text=True, check=True)
            assert int(child.stdout) == address[1]
            with socket.socket() as impostor:
                with pytest.raises(OSError):
                    impostor.bind(address)


def test_cdp_uses_fresh_profile_and_checks_browser_identity(tmp_path):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({'webSocketDebuggerUrl': f'ws://127.0.0.1:{self.server.server_port}/devtools/browser/impostor'}).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body)
        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    class Alive:
        def poll(self): return None
    try:
        (tmp_path / 'DevToolsActivePort').write_text(f'{server.server_port}\n/devtools/browser/owned\n')
        with pytest.raises(TimeoutError):
            runner._wait_cdp(tmp_path, Alive(), timeout=0.3)
        assert thread.is_alive()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_cdp_child_exit_and_missing_file_timeout(tmp_path):
    class Process:
        def __init__(self, status): self.status = status
        def poll(self): return self.status
    for status in (1, -9):
        with pytest.raises(RuntimeError, match=rf'Chromium.*return code {status}'):
            runner._wait_cdp(tmp_path, Process(status), timeout=0.2)
    with pytest.raises(TimeoutError):
        runner._wait_cdp(tmp_path, Process(None), timeout=0.2)


def test_cdp_reports_exit_after_endpoint_identity_check(tmp_path, monkeypatch):
    class Process:
        def __init__(self): self.statuses = iter((None, -11))
        def poll(self): return next(self.statuses)
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{"webSocketDebuggerUrl":"ws://127.0.0.1:1234/devtools/browser/owned"}'
    (tmp_path / 'DevToolsActivePort').write_text('1234\n/devtools/browser/owned\n')
    monkeypatch.setattr(runner.urllib.request, 'urlopen', lambda *args, **kwargs: Response())
    with pytest.raises(RuntimeError, match=r'Chromium.*return code -11'):
        runner._wait_cdp(tmp_path, Process(), timeout=0.2)


def test_summary_requires_restart_and_success():
    for value in ('', 'not json', '{}', json.dumps({'e2e_ok': True, 'restart_persistence_verified': False})):
        with pytest.raises((ValueError, json.JSONDecodeError)):
            runner._validate_summary(value, restarted=True)
    with pytest.raises(ValueError):
        runner._validate_summary(json.dumps({'e2e_ok': True, 'restart_persistence_verified': True}), restarted=False)
    with pytest.raises(ValueError):
        runner._validate_summary(json.dumps({'e2e_ok': True, 'restart_persistence_verified': True}), restarted=True)


def test_summary_requires_observed_evidence():
    summary = {
        'e2e_ok': True, 'restart_persistence_verified': True,
        'screenshots': ['public.png'], 'contrast_samples': 20,
        'contrast_failures': 0, 'min_contrast_ratio': 4.5,
        'states_scanned': ['public_1440', 'public_390'],
        'viewports_checked_no_overflow': [320, 390, 768, 1440],
        'tap_target_audit_390_checked': 5,
        'reduced_motion_transition_duration': '0s',
        'click_through_log': ['upload', 'restart'],
    }
    assert runner._validate_summary(json.dumps(summary), True) == summary
    for key, value in [('screenshots', []), ('contrast_samples', 0),
                       ('contrast_failures', 1), ('min_contrast_ratio', None),
                       ('states_scanned', []), ('viewports_checked_no_overflow', []),
                       ('tap_target_audit_390_checked', 0),
                       ('reduced_motion_transition_duration', ''),
                       ('click_through_log', [])]:
        invalid = dict(summary, **{key: value})
        with pytest.raises(ValueError, match='summary'):
            runner._validate_summary(json.dumps(invalid), True)


def test_stop_process_kills_and_reaps_after_timeout():
    class Process:
        def __init__(self):
            self.calls = []
        def poll(self):
            return None
        def terminate(self):
            self.calls.append('terminate')
        def kill(self):
            self.calls.append('kill')
        def wait(self, timeout):
            self.calls.append('wait')
            if self.calls.count('wait') == 1:
                raise subprocess.TimeoutExpired('process', timeout)
    proc = Process()
    runner._stop_process(proc)
    assert proc.calls == ['terminate', 'wait', 'kill', 'wait']


def test_stop_process_reaps_real_child():
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        runner._stop_process(proc)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_main_reaps_e2e_on_timeout_and_chromium_crash(monkeypatch, tmp_path):
    real_popen = subprocess.Popen
    children = []
    monkeypatch.setattr(sys, 'argv', ['runner'])
    monkeypatch.setenv('P07_QA_DIR', str(tmp_path))
    monkeypatch.setattr(runner, '_preflight', lambda _: {'executables': {'chromium': 'fake-chromium', 'node': 'fake-node'}})
    monkeypatch.setattr(runner, 'hash_password', lambda _: 'hash')
    monkeypatch.setattr(runner, '_wait_health', lambda *a, **k: None)
    monkeypatch.setattr(runner, '_wait_cdp', lambda *a, **k: 1234)
    monkeypatch.setattr(runner.subprocess, 'run', lambda *a, **k: None)
    crash = [False]

    def spawn(command, **kwargs):
        if command[0] == 'fake-chromium' and crash[0]:
            child = real_popen([sys.executable, '-c', 'pass'])
            child.wait()
        else:
            child = real_popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        children.append(child)
        return child

    monkeypatch.setattr(runner.subprocess, 'Popen', spawn)
    monkeypatch.setattr(runner, '_start_server', lambda *a: spawn(['server']))
    clock = iter([0, 151])
    real_time = runner.time
    class Clock:
        monotonic = staticmethod(lambda: next(clock))
        sleep = staticmethod(real_time.sleep)
    monkeypatch.setattr(runner, 'time', Clock)
    try:
        with pytest.raises(TimeoutError, match='E2E script timed out'):
            runner.main()
        assert len(children) == 3 and all(p.poll() is not None for p in children)
        crash[0] = True
        clock = iter([0])
        with pytest.raises(RuntimeError, match='Chromium exited during E2E'):
            runner.main()
        assert len(children) == 6 and all(p.poll() is not None for p in children)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()


def test_run_directory_never_overwrites_existing_evidence(tmp_path):
    (tmp_path / 'summary.json').write_text('old evidence')
    first = runner._new_run_dir(tmp_path)
    second = runner._new_run_dir(tmp_path)
    assert first != second
    assert first.parent == second.parent == tmp_path
    assert (tmp_path / 'summary.json').read_text() == 'old evidence'


def test_preflight_records_observed_versions(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, '_find_node', lambda: '/node')
    monkeypatch.setattr(runner, '_find_chromium', lambda: '/chrome')
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=f'version for {command[0]}\n')
    monkeypatch.setattr(runner.subprocess, 'run', run)
    manifest = runner._preflight(tmp_path)
    assert manifest['versions']['node'] == 'version for /node'
    assert manifest['versions']['chromium'] == 'version for /chrome'
    assert manifest['versions']['ffmpeg'] == 'version for ffmpeg'
    assert json.loads((tmp_path / 'manifest.json').read_text()) == manifest


def test_health_rejects_dead_owned_server(monkeypatch):
    class Dead:
        def poll(self):
            return 1
    monkeypatch.setattr(runner.urllib.request, 'urlopen', lambda *a, **k: pytest.fail('must check child first'))
    with pytest.raises(RuntimeError, match='server'):
        runner._wait_health(12345, process=Dead())


def test_health_rejects_child_exit_during_successful_response(monkeypatch):
    class Process:
        calls = 0
        def poll(self):
            self.calls += 1
            return None if self.calls == 1 else 1
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setattr(runner.urllib.request, 'urlopen', lambda *args, **kwargs: Response())
    with pytest.raises(RuntimeError, match='server'):
        runner._wait_health(12345, process=Process())


def test_chrome_start_failure_keeps_server_log_and_summary(monkeypatch, tmp_path):
    monkeypatch.setenv('P07_QA_DIR', str(tmp_path))
    monkeypatch.setattr(runner, '_preflight', lambda directory: {'executables': {'node': '/node', 'chromium': '/chrome'}})
    monkeypatch.setattr(runner, 'hash_password', lambda _: 'hash')
    monkeypatch.setattr(runner.subprocess, 'run', lambda *a, **k: None)
    stopped = []
    server = object()
    def start(*args):
        args[-1].write('server diagnostic\n')
        args[-1].flush()
        return server
    monkeypatch.setattr(runner, '_start_server', start)
    monkeypatch.setattr(runner, '_stop_process', stopped.append)
    monkeypatch.setattr(runner.subprocess, 'Popen', lambda *a, **k: (_ for _ in ()).throw(OSError('chrome failed')))
    with pytest.raises(OSError, match='chrome failed'):
        runner.main()
    run_dir = next(tmp_path.iterdir())
    assert [proc for proc in stopped if proc is not None] == [server]
    assert json.loads((run_dir / 'summary.json').read_text())['e2e_ok'] is False
    assert 'server diagnostic' in (run_dir / 'server.log').read_text()


def test_fixture_uses_explicit_attempt_and_persisted_retry(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    import app.worker as worker

    db = tmp_path / 'qa.db'
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE reports (id TEXT, road_location TEXT);
            CREATE TABLE attempts (id TEXT, report_id TEXT, status TEXT);
            INSERT INTO reports VALUES ('other', 'Jalan Kosong'), ('fail', 'Jalan Gagal'), ('mixed', 'Jalan Campur');
            INSERT INTO attempts VALUES ('other-attempt', 'other', 'processing'),
                ('fail-attempt', 'fail', 'processing'), ('mixed-attempt', 'mixed', 'processing');
        """)
    detector = runner._QaFixtureDetector(str(db))
    from app.contracts import Frame
    image = SimpleNamespace(metadata=Frame(32, 24, 0, 0))
    def process(store, runtime, attempt_id, worker_id):
        return detector.detect(image)
    monkeypatch.setattr(worker, 'process_attempt_video', process)
    runner._bind_qa_attempt_context()
    with pytest.raises(RuntimeError, match='injected transient failure'):
        worker.process_attempt_video(None, None, 'fail-attempt', None)
    assert worker.process_attempt_video(None, None, 'other-attempt', None) == []
    assert len(worker.process_attempt_video(None, None, 'mixed-attempt', None)) == 2
    with pytest.raises(RuntimeError, match='injected transient failure'):
        worker.process_attempt_video(None, None, 'fail-attempt', None)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE attempts SET status='failed' WHERE id='fail-attempt'")
        conn.execute("INSERT INTO attempts VALUES ('retry', 'fail', 'processing')")
    detector = runner._QaFixtureDetector(str(db))
    assert worker.process_attempt_video(None, None, 'retry', None) == []
    with pytest.raises(RuntimeError, match='attempt'):
        detector.detect(image)
    with pytest.raises(RuntimeError, match='attempt'):
        worker.process_attempt_video(None, None, 'missing', None)
