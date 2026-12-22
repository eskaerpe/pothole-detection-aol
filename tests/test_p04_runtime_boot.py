import os
import subprocess
import sys

from app.auth import hash_password


def run_boot(env, code):
    clean = {k: v for k, v in os.environ.items() if not k.startswith('POTHOLE_')}
    clean.update(env)
    return subprocess.run([sys.executable, '-c', code], env=clean, text=True, capture_output=True)


def test_missing_config_fails_startup_instead_of_health_only():
    result = run_boot({}, "from app.main import app; from fastapi.testclient import TestClient\nwith TestClient(app): pass")
    assert result.returncode != 0
    assert 'POTHOLE_ADMIN_PASSWORD_HASH' in result.stderr


def test_missing_paths_explained():
    result = run_boot({'POTHOLE_ADMIN_PASSWORD_HASH': hash_password('test-password')}, 'import app.main')
    assert result.returncode != 0
    assert 'POTHOLE_DATABASE_PATH' in result.stderr
    assert 'POTHOLE_PRIVATE_STORAGE_PATH' in result.stderr


def test_secure_default_and_explicit_local_cookie_override(tmp_path):
    env = {'POTHOLE_ADMIN_PASSWORD_HASH': hash_password('test-password'),
           'POTHOLE_DATABASE_PATH': str(tmp_path / 'db.sqlite'),
           'POTHOLE_PRIVATE_STORAGE_PATH': str(tmp_path / 'private')}
    code = """from app.main import app
from fastapi.testclient import TestClient
with TestClient(app) as c:
    assert c.get('/health').status_code == 200
    assert c.post('/reports').status_code != 404
    response = c.post('/auth/login', json={'password':'test-password'}, headers={'X-Requested-With':'XMLHttpRequest'})
    assert response.status_code == 200
    print(response.headers['set-cookie'])
    print(c.get('/admin/reports').status_code)
"""
    secure = run_boot(env, code)
    assert secure.returncode == 0, secure.stderr
    assert 'Secure' in secure.stdout and '401' in secure.stdout
    env['POTHOLE_LOCAL_INSECURE_COOKIE'] = '1'
    local = run_boot(env, code)
    assert local.returncode == 0, local.stderr
    assert 'Secure' not in local.stdout and '200' in local.stdout


def test_invalid_cookie_override_fails_closed(tmp_path):
    env = {'POTHOLE_ADMIN_PASSWORD_HASH': hash_password('test-password'),
           'POTHOLE_DATABASE_PATH': str(tmp_path / 'db.sqlite'),
           'POTHOLE_PRIVATE_STORAGE_PATH': str(tmp_path / 'private'),
           'POTHOLE_LOCAL_INSECURE_COOKIE': 'true'}
    result = run_boot(env, 'import app.main')
    assert result.returncode != 0
    assert 'POTHOLE_LOCAL_INSECURE_COOKIE' in result.stderr
