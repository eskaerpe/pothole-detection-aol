import math
import os
import subprocess
import sys

import pytest

from app.auth import hash_password
from app.contracts import Detection, Frame, InvalidTransition, transition


def test_health_is_only_a_foundation_smoke_check(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith('POTHOLE_')}
    env.update({
        'POTHOLE_ADMIN_PASSWORD_HASH': hash_password('test-password'),
        'POTHOLE_DATABASE_PATH': str(tmp_path / 'db.sqlite'),
        'POTHOLE_PRIVATE_STORAGE_PATH': str(tmp_path / 'private'),
    })
    code = """from app.main import app
from fastapi.testclient import TestClient
with TestClient(app) as client:
    response = client.get('/health')
    assert response.status_code == 200
    assert response.json() == {'status': 'ok', 'ai_ready': False}
"""
    result = subprocess.run([sys.executable, '-c', code], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_detection_accepts_pixel_edge_box():
    frame = Frame(width=100, height=50, index=0, timestamp_ms=0)
    detection = Detection(frame=frame, label='pothole', confidence=1.0, box=(0, 0, 100, 50))
    assert detection.box == (0, 0, 100, 50)


@pytest.mark.parametrize('box', [(-1, 0, 10, 10), (0, 0, 101, 50), (2, 0, 2, 1), (0, 4, 1, 3), (0, 0, math.nan, 1)])
def test_invalid_boxes_are_rejected(box):
    with pytest.raises(ValueError):
        Detection(frame=Frame(100, 50, 0, 0), label='pothole', confidence=0.5, box=box)


@pytest.mark.parametrize('label,confidence', [('car', 0.5), ('pothole', -0.1), ('pothole', 1.1), ('pothole', math.nan)])
def test_invalid_class_and_confidence_are_rejected(label, confidence):
    with pytest.raises(ValueError):
        Detection(frame=Frame(100, 50, 0, 0), label=label, confidence=confidence, box=(0, 0, 1, 1))


@pytest.mark.parametrize('width,height,index,timestamp', [(0, 1, 0, 0), (1, 0, 0, 0), (1, 1, -1, 0), (1, 1, 0, -1), (1, 1, 0, math.nan)])
def test_invalid_frame_is_rejected(width, height, index, timestamp):
    with pytest.raises(ValueError):
        Frame(width, height, index, timestamp)


@pytest.mark.parametrize('dimension,source,target', [
    ('selection', 'pending', 'selected'), ('selection', 'selected', 'pending'),
    ('processing', 'queued', 'processing'), ('processing', 'processing', 'succeeded'),
    ('processing', 'processing', 'failed'), ('processing', 'processing', 'interrupted'),
    ('review', 'not_reviewed', 'confirmed'), ('review', 'not_reviewed', 'no_confirmed_finding'),
    ('review', 'not_reviewed', 'needs_further_inspection'),
    ('review', 'confirmed', 'no_confirmed_finding'),
    ('review', 'confirmed', 'needs_further_inspection'),
    ('review', 'no_confirmed_finding', 'confirmed'),
    ('review', 'no_confirmed_finding', 'needs_further_inspection'),
    ('review', 'needs_further_inspection', 'confirmed'),
    ('review', 'needs_further_inspection', 'no_confirmed_finding'),
])
def test_allowed_transitions(dimension, source, target):
    assert transition(dimension, source, target) == target


@pytest.mark.parametrize('dimension,source,target', [
    ('processing', 'queued', 'succeeded'), ('processing', 'failed', 'processing'),
    ('selection', 'rejected', 'selected'), ('review', 'confirmed', 'not_reviewed'),
    ('missing', 'pending', 'selected'), ('processing', 'bogus', 'processing'),
])
def test_invalid_transitions_rejected(dimension, source, target):
    with pytest.raises(InvalidTransition):
        transition(dimension, source, target)
