import sqlite3

import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient

from app.auth import AuthConfig, AuthManager, hash_password


@pytest.fixture
def auth(tmp_path):
    clock = [1000.0]
    config = AuthConfig(password_hash=hash_password('correct horse battery staple'), secure_cookie=True,
                        session_seconds=60, login_limit=2, login_window_seconds=30)
    manager = AuthManager(tmp_path / 'auth.sqlite', config, clock=lambda: clock[0])
    manager.initialize()
    app = FastAPI()
    app.include_router(manager.router)

    @app.get('/private')
    def private(session=Depends(manager.require_session)):
        return {'ok': True}

    @app.post('/private')
    def mutate(session=Depends(manager.require_csrf)):
        return {'ok': True}

    return manager, TestClient(app), clock


def login(client, password='correct horse battery staple'):
    return client.post('/auth/login', json={'password': password}, headers={'X-Requested-With': 'XMLHttpRequest'})


def test_password_hash_and_login_cookie(auth):
    manager, client, _ = auth
    assert client.get('/private').status_code == 401
    assert client.post('/auth/login', json={'password': 'correct horse battery staple'}).status_code == 403
    response = login(client)
    assert response.status_code == 200
    cookie = response.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'secure' in cookie and 'samesite=strict' in cookie
    client.base_url = client.base_url.copy_with(scheme='https')
    assert client.get('/private').status_code == 200
    with sqlite3.connect(manager.path) as db:
        stored = str(db.execute('select * from auth_sessions').fetchall())
    assert client.cookies.get('admin_session') not in stored
    assert 'correct horse battery staple' not in stored


def test_csrf_expiry_logout_and_session_rotation(auth):
    _, client, clock = auth
    client.base_url = client.base_url.copy_with(scheme='https')
    first = login(client).json()['csrf_token']
    original = client.cookies.get('admin_session')
    assert client.post('/private').status_code == 403
    assert client.post('/private', headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert client.post('/private', headers={'X-CSRF-Token': first}).status_code == 200
    second = login(client).json()['csrf_token']
    assert client.cookies.get('admin_session') != original
    assert client.post('/private', headers={'X-CSRF-Token': first}).status_code == 403
    assert client.post('/auth/logout', headers={'X-CSRF-Token': second}).status_code == 204
    assert client.get('/private').status_code == 401
    login(client)
    clock[0] += 60
    assert client.get('/private').status_code == 401


def test_bounded_login_attempts_and_window(auth):
    _, client, clock = auth
    assert login(client, 'wrong').status_code == 401
    assert login(client, 'wrong').status_code == 401
    assert login(client).status_code == 429
    clock[0] += 31
    assert login(client).status_code == 200


def test_credential_rotation_revokes_existing_sessions(auth):
    manager, client, _ = auth
    client.base_url = client.base_url.copy_with(scheme='https')
    assert login(client).status_code == 200
    assert client.get('/private').status_code == 200
    replacement = AuthManager(manager.path, AuthConfig(password_hash=hash_password('new password'), secure_cookie=True))
    replacement.initialize()
    app = FastAPI()
    app.include_router(replacement.router)

    @app.get('/private')
    def private(session=Depends(replacement.require_session)):
        return {'ok': True}

    rotated_client = TestClient(app, base_url='https://testserver', cookies=client.cookies)
    assert rotated_client.get('/private').status_code == 401
    assert client.get('/private').status_code == 401
    assert login(client).status_code != 200
    assert login(rotated_client, 'new password').status_code == 200
    assert rotated_client.get('/private').status_code == 200


def test_login_limit_isolated_by_peer(auth):
    _, client, _ = auth
    attacker = TestClient(client.app, client=('192.0.2.1', 123))
    admin = TestClient(client.app, client=('192.0.2.2', 456))
    assert login(attacker, 'wrong').status_code == 401
    assert login(attacker, 'wrong').status_code == 401
    assert login(attacker).status_code == 429
    assert login(admin).status_code == 200


def test_invalid_configuration_and_malformed_hash():
    with pytest.raises(ValueError):
        AuthConfig(password_hash='plaintext')
    with pytest.raises(ValueError):
        AuthConfig(password_hash=hash_password('password'), session_seconds=0)
