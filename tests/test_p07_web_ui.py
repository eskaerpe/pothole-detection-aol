import subprocess

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.contracts import Detection
from app.main import create_app
from app.video_processing import VideoLimits
from app.worker import ProcessingConfig


class _UiFixtureDetector:
    simulated = True

    def detect(self, image):
        return [Detection(image.metadata, 'pothole', 0.88, (2, 2, 16, 14))]


@pytest.fixture
def h264_clip(tmp_path):
    path = tmp_path / 'ui-clip.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
         'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
         '-threads', '1', '-pix_fmt', 'yuv420p', str(path)],
        check=True, timeout=15,
    )
    return path


def _app(tmp_path):
    cfg = ProcessingConfig(
        limits=VideoLimits(100_000, 10.0, 64, 64, 10, 1, 10.0),
        interval_seconds=2.0,
        max_source_frames=10,
        threshold=0.5,
        model_id='simulated-fixture',
        weights_id='simulated-none',
        config_id='p07-ui-v1',
        dataset_id='none',
        sampling_policy='time-2.0s',
    )
    return create_app(
        tmp_path / 'db.sqlite',
        tmp_path / 'private',
        AuthConfig(hash_password('admin-secret'), secure_cookie=False),
        max_upload_bytes=100_000,
        max_storage_bytes=1_000_000,
        detector_adapter=_UiFixtureDetector(),
        processing_config=cfg,
    )


def test_public_and_admin_ui_pages_serve_without_leaking_private_data(tmp_path, h264_clip):
    app = _app(tmp_path)
    with TestClient(app) as client:
        up = client.post(
            '/reports',
            headers={
                'X-Road-Location': 'Jalan Rahasia Uji',
                'X-Observed-Date': '2026-11-30',
                'X-Consent': 'true',
                'Content-Type': 'video/mp4',
            },
            content=h264_clip.read_bytes(),
        )
        assert up.status_code == 201

        pub = client.get('/')
        assert pub.status_code == 200
        assert 'Bantu catat kondisi jalan.' in pub.text
        assert 'Jalan Rahasia Uji' not in pub.text
        assert '/static/app.css' in pub.text
        assert '/static/public.js' in pub.text

        # Unauthenticated /admin shows login gate and zero private report data.
        adm_anon = client.get('/admin')
        assert adm_anon.status_code == 200
        assert 'no-store' in adm_anon.headers.get('cache-control', '')
        assert 'admin-login-form' in adm_anon.text
        assert 'admin-workspace' not in adm_anon.text
        assert 'Jalan Rahasia Uji' not in adm_anon.text

        # Static assets work and never expose private storage.
        assert client.get('/static/app.css').status_code == 200
        assert client.get('/static/public.js').status_code == 200
        assert client.get('/static/admin.js').status_code == 200

        # After login, /admin renders the authenticated workspace shell.
        login = client.post(
            '/auth/login',
            json={'password': 'admin-secret'},
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        assert login.status_code == 200
        adm_auth = client.get('/admin')
        assert adm_auth.status_code == 200
        assert 'admin-workspace' in adm_auth.text
        assert 'admin-login-form' not in adm_auth.text
