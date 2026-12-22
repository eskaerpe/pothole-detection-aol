import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.main import create_app

ADMIN_JS = Path(__file__).resolve().parent.parent / 'app' / 'static' / 'admin.js'


@pytest.fixture
def media(tmp_path):
    video = tmp_path / 'v.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2', '-t', '1',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    data = video.read_bytes()
    app = create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                     AuthConfig(hash_password('password'), secure_cookie=False), max_upload_bytes=100000)
    with TestClient(app) as c:
        h = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27', 'X-Consent': 'true', 'Content-Type': 'video/mp4'}
        rid = c.post('/reports', content=data, headers=h).json()['id']
        url = f'/admin/reports/{rid}/media'
        assert c.get(url, headers={'Range': 'bytes=0-9'}).status_code == 401  # auth tetap wajib
        c.post('/auth/login', json={'password': 'password'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        yield c, url, data


def test_full_response_advertises_ranges(media):
    c, url, data = media
    r = c.get(url)
    assert r.status_code == 200 and r.content == data
    assert r.headers['accept-ranges'] == 'bytes'
    assert r.headers['content-length'] == str(len(data))


def test_range_returns_206_partial(media):
    c, url, data = media
    r = c.get(url, headers={'Range': 'bytes=10-99'})
    assert r.status_code == 206
    assert r.content == data[10:100]
    assert r.headers['content-range'] == f'bytes 10-99/{len(data)}'
    assert r.headers['content-length'] == '90'


def test_open_ended_and_suffix_ranges(media):
    c, url, data = media
    r = c.get(url, headers={'Range': f'bytes={len(data) - 5}-'})
    assert r.status_code == 206 and r.content == data[-5:]
    r = c.get(url, headers={'Range': 'bytes=-7'})
    assert r.status_code == 206 and r.content == data[-7:]
    r = c.get(url, headers={'Range': f'bytes=0-{len(data) * 10}'})
    assert r.status_code == 206 and r.content == data


def test_unsatisfiable_range_416(media):
    c, url, data = media
    r = c.get(url, headers={'Range': f'bytes={len(data)}-'})
    assert r.status_code == 416
    assert r.headers['content-range'] == f'bytes */{len(data)}'


def test_malformed_range_falls_back_to_full(media):
    c, url, data = media
    r = c.get(url, headers={'Range': 'bytes=abc'})
    assert r.status_code == 200 and r.content == data


def test_putar_di_video_seeks_to_detection_second():
    js = ADMIN_JS.read_text(encoding='utf-8')
    assert 'det.timestamp_ms / 1000' in js
    i = js.index("'Putar di video'")
    block = js[i:i + 900]
    assert 'loadedmetadata' in block and 'readyState' in block and 'currentTime = target' in block
