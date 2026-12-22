import errno
import os
import sqlite3
from collections import namedtuple

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app
from app.private_upload import PrivateUploadStore

HEADERS = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27',
           'X-Consent': 'true', 'Content-Type': 'video/mp4'}
Usage = namedtuple('usage', 'f_bavail f_frsize')


@pytest.fixture
def setup_app(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                     AuthConfig(hash_password('password')), max_upload_bytes=100)
    monkeypatch.setattr(PrivateUploadStore, '_validate', lambda *args: None)
    return app, tmp_path


def assert_clean(tmp_path):
    root = tmp_path / 'private'
    assert {p.name for p in root.iterdir()} == {'bundles', 'staging'}
    assert all(p.is_dir() and not p.is_symlink() and not list(p.iterdir()) for p in root.iterdir())
    with sqlite3.connect(tmp_path / 'db.sqlite') as db:
        assert db.execute('SELECT count(*) FROM reports').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM report_consents').fetchone()[0] == 0


@pytest.mark.parametrize('stage', ['incoming', 'copy'])
@pytest.mark.parametrize('error_number', [errno.ENOSPC, errno.EACCES])
def test_write_failures_are_clean(setup_app, monkeypatch, stage, error_number):
    app, root = setup_app
    import app.main as main
    import app.private_upload as private_upload

    original_fdopen = os.fdopen
    injected = []

    class BrokenWriter:
        def __init__(self, wrapped):
            self.wrapped = wrapped
        def __enter__(self):
            self.wrapped.__enter__()
            return self
        def __exit__(self, *args):
            return self.wrapped.__exit__(*args)
        def write(self, data):
            injected.append(stage)
            raise OSError(error_number, 'simulated write failure')
        def __getattr__(self, name):
            return getattr(self.wrapped, name)

    def fdopen(fd, mode, *args, **kwargs):
        wrapped = original_fdopen(fd, mode, *args, **kwargs)
        target_mode = 'w+b' if stage == 'incoming' else 'wb'
        return BrokenWriter(wrapped) if mode == target_mode else wrapped

    monkeypatch.setattr(os, 'fdopen', fdopen)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert injected == [stage]
    assert_clean(root)


def test_disk_usage_failure_fails_closed(setup_app, monkeypatch):
    app, root = setup_app
    def fail(_):
        raise PermissionError(errno.EACCES, 'denied')
    monkeypatch.setattr(os, 'fstatvfs', fail)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert_clean(root)


def test_insufficient_free_space_rejected_before_body(setup_app, monkeypatch):
    app, root = setup_app
    monkeypatch.setattr(os, 'fstatvfs', lambda _: Usage(100, 1))
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert_clean(root)


@pytest.mark.parametrize('fail_at', [2, 3])
def test_free_space_drop_during_either_write_is_clean(setup_app, monkeypatch, fail_at):
    app, root = setup_app
    calls = 0
    def usage(_):
        nonlocal calls
        calls += 1
        return Usage(0, 1) if calls == fail_at else Usage(1000, 1)
    monkeypatch.setattr(os, 'fstatvfs', usage)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert calls >= fail_at
    assert_clean(root)


@pytest.mark.parametrize('error', [OSError(errno.ENOSPC, 'full'), PermissionError(errno.EACCES, 'denied')])
def test_temporary_creation_failures_are_clean(setup_app, monkeypatch, error):
    app, root = setup_app
    original_open = os.open
    injected = []
    def fail_incoming(path, *args, **kwargs):
        if isinstance(path, str) and path.startswith('.incoming-'):
            injected.append(path)
            raise error
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(os, 'open', fail_incoming)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert len(injected) == 1
    assert_clean(root)


@pytest.mark.parametrize('error', [OSError(errno.ENOSPC, 'full'), PermissionError(errno.EACCES, 'denied')])
def test_finalization_failure_removes_temporary_files(setup_app, monkeypatch, error):
    app, root = setup_app
    monkeypatch.setattr('app.private_upload.os.link', lambda *args, **kwargs: (_ for _ in ()).throw(error))
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert_clean(root)


def test_free_space_reservations_are_atomic_and_released():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.upload_capacity import UploadCapacity, UploadCapacityExceeded

    capacity = UploadCapacity(max_active=2, max_storage_bytes=1000, reservation_bytes=200,
                              used_bytes=lambda: 0, free_bytes=lambda: 250)
    entered = threading.Event()
    release = threading.Event()
    def hold():
        with capacity.reserve():
            entered.set()
            assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(hold)
        assert entered.wait(10)
        try:
            with pytest.raises(UploadCapacityExceeded):
                with capacity.reserve():
                    pass
        finally:
            release.set()
        future.result()
    with capacity.reserve():
        pass


@pytest.mark.parametrize('code', [sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY,
                                  sqlite3.SQLITE_PERM, sqlite3.SQLITE_CANTOPEN])
@pytest.mark.parametrize('stage', ['connect', 'consent', 'commit'])
def test_sqlite_storage_failure_rolls_back(setup_app, monkeypatch, code, stage):
    from app.batch_store import BatchStore
    app, root = setup_app
    original = BatchStore.connect
    error = sqlite3.OperationalError('injected storage failure')
    error.sqlite_errorcode = code

    class ConnectionProxy:
        def __init__(self, db):
            self.db = db
        def __enter__(self):
            self.db.__enter__()
            return self
        def execute(self, sql, *args):
            if stage == 'consent' and sql.startswith('INSERT INTO report_consents'):
                raise error
            return self.db.execute(sql, *args)
        def __exit__(self, typ, value, traceback):
            if stage == 'commit' and typ is None:
                self.db.rollback()
                raise error
            return self.db.__exit__(typ, value, traceback)
    def connect(store):
        if stage == 'connect':
            raise error
        return ConnectionProxy(original(store))
    monkeypatch.setattr(BatchStore, 'connect', connect)
    with TestClient(app) as client:
        assert client.post('/reports', headers=HEADERS, content=b'abc').status_code == 503
    assert_clean(root)


def test_real_sqlite_commit_failure_rolls_back_upload(setup_app, monkeypatch):
    from app.batch_store import BatchStore

    app, root = setup_app
    with sqlite3.connect(root / 'db.sqlite') as db:
        db.executescript('''
            CREATE TABLE commit_failure_parent (id INTEGER PRIMARY KEY);
            CREATE TABLE commit_failure_child (
                parent_id INTEGER REFERENCES commit_failure_parent(id)
                    DEFERRABLE INITIALLY DEFERRED
            );
            CREATE TRIGGER fail_upload_commit AFTER INSERT ON report_consents
            BEGIN
                INSERT INTO commit_failure_child VALUES (1);
            END;
        ''')

    original = BatchStore.connect
    events = []

    def connect(store):
        db = original(store)
        def trace(statement):
            if statement in ('COMMIT', 'ROLLBACK'):
                events.append((statement, sorted(p.name for p in (root / 'private').iterdir())))
        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(BatchStore, 'connect', connect)
    with TestClient(app) as client, pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY constraint failed'):
        client.post('/reports', headers=HEADERS, content=b'abc')

    assert [event for event, _ in events] == ['COMMIT', 'ROLLBACK']
    assert any(not name.startswith('.') for name in events[0][1])
    assert_clean(root)
    with sqlite3.connect(root / 'db.sqlite') as db:
        assert db.execute('SELECT count(*) FROM commit_failure_child').fetchone()[0] == 0


def test_unrelated_sqlite_failure_is_not_masked(setup_app, monkeypatch):
    from app.batch_store import BatchStore
    app, root = setup_app
    error = sqlite3.OperationalError('unrelated')
    error.sqlite_errorcode = sqlite3.SQLITE_ERROR
    def fail(_):
        raise error
    monkeypatch.setattr(BatchStore, 'connect', fail)
    with TestClient(app) as client, pytest.raises(sqlite3.OperationalError):
        client.post('/reports', headers=HEADERS, content=b'abc')
    assert_clean(root)
