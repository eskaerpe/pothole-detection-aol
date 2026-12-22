"""Observe existing detector boundaries during P04 requests, not future backends."""
import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.contracts import Frame
from app.detector import FixtureDetector, ImageFrame
from app.main import create_app
import app.detector as detector


def test_upload_and_selection_do_not_call_existing_detector_boundaries(tmp_path):
    video = tmp_path / 'input.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:rate=2',
         '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)],
        check=True, timeout=15,
    )
    app = create_app(tmp_path / 'db.sqlite', tmp_path / 'private',
                     AuthConfig(hash_password('password'), secure_cookie=False),
                     max_upload_bytes=100000)
    headers = {'X-Road-Location': 'A', 'X-Observed-Date': '2026-11-27',
               'X-Consent': 'true', 'Content-Type': 'video/mp4'}

    with patch.object(detector, 'run_detector', wraps=detector.run_detector) as run_frame, \
         patch.object(detector, 'run_image_detector', wraps=detector.run_image_detector) as run_image, \
         patch.object(FixtureDetector, 'detect', autospec=True, return_value=()) as detect:
        # Positive control: the spies see real calls through both existing boundaries.
        frame = Frame(1, 1, 0, 0)
        adapter = FixtureDetector({})
        detector.run_detector(adapter, frame, 0.5)
        detector.run_image_detector(adapter, ImageFrame(frame, b'\x00\x00\x00'), 0.5)
        assert run_frame.call_count == 1
        assert run_image.call_count == 1
        assert detect.call_count == 2
        run_frame.reset_mock()
        run_image.reset_mock()
        detect.reset_mock()

        with TestClient(app) as client:
            uploaded = client.post('/reports', content=video.read_bytes(), headers=headers)
            assert uploaded.status_code == 201, uploaded.text
            assert (run_frame.call_count, run_image.call_count, detect.call_count) == (0, 0, 0)

            login = client.post('/auth/login', json={'password': 'password'},
                                headers={'X-Requested-With': 'XMLHttpRequest'})
            assert login.status_code == 200, login.text
            selected = client.post(f"/admin/reports/{uploaded.json()['id']}/select",
                                   headers={'X-CSRF-Token': login.json()['csrf_token']})
            assert selected.status_code == 200, selected.text
            assert selected.json()['selection'] == 'selected'
            assert (run_frame.call_count, run_image.call_count, detect.call_count) == (0, 0, 0)
