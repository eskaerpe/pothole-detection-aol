from fastapi.testclient import TestClient

from app import main
from app.auth import AuthConfig, hash_password


def test_demo_configuration_uses_approved_sampling_envelope(monkeypatch):
    monkeypatch.setenv('POTHOLE_ADMIN_PASSWORD_HASH', 'pbkdf2_sha256$600000$' + '00' * 16 + '$' + '00' * 32)
    monkeypatch.setenv('POTHOLE_DATABASE_PATH', '/unused/database')
    monkeypatch.setenv('POTHOLE_PRIVATE_STORAGE_PATH', '/unused/storage')
    monkeypatch.setenv('POTHOLE_DEMO_FIXTURE_MODE', '1')
    captured = {}
    monkeypatch.setattr(main, 'create_app', lambda *args, **kwargs: captured.update(kwargs))

    main._configured_app()

    config = captured['processing_config']
    assert config.interval_seconds == 2.0
    assert config.limits.max_frames == 35
    assert config.limits.max_width == 1920
    assert config.limits.max_height == 1080
    assert config.limits.max_duration_seconds == 60.0
    assert config.limits.max_bytes == 30_000_000
    assert config.sampling_policy == 'time-2.0s'
    assert config.limits.timeout_seconds == 60.0
    assert config.max_source_frames == 3600
    assert captured['max_evidence_bytes'] == 6_220_817


def test_create_app_derives_default_1080p_ppm_evidence_cap(tmp_path):
    auth_cfg = AuthConfig(hash_password('secret-pw'), secure_cookie=False)
    app = main.create_app(tmp_path / 'db.sqlite', tmp_path / 'private', auth_cfg)
    with TestClient(app):
        assert app.state.storage_runtime.evidence.max_bytes == 6_220_817
