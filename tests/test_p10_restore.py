from hashlib import sha256
from io import BytesIO
import shutil
import sqlite3
import subprocess
import time

from fastapi.testclient import TestClient
from PIL import Image

from app.auth import AuthConfig, hash_password
from app.main import create_app
from test_p06_worker_recovery import LabeledFixtureDetector, _make_config, h264_video


def inventory(directory):
    return {p.relative_to(directory): sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file()}


def test_offline_restore(tmp_path, h264_video):
    source, backup, restored = [tmp_path / n for n in ("source", "backup", "restored")]
    source.mkdir(mode=0o700)
    auth = AuthConfig(hash_password("fixture-only"), secure_cookie=False)

    def application(base):
        return create_app(base / "db.sqlite", base / "private", auth,
                          max_upload_bytes=100_000, max_storage_bytes=1_000_000,
                          detector_adapter=LabeledFixtureDetector(),
                          processing_config=_make_config(auto_close=False))

    def login(client):
        response = client.post("/auth/login", json={"password": "fixture-only"},
                               headers={"X-Requested-With": "XMLHttpRequest"})
        return {"X-CSRF-Token": response.json()["csrf_token"]}

    with TestClient(application(source)) as client:
        headers = {"X-Road-Location": "Fixture", "X-Observed-Date": "2026-11-30",
                   "X-Consent": "true", "Content-Type": "video/mp4"}
        video = h264_video.read_bytes()
        report = client.post("/reports", headers=headers, content=video).json()["id"]
        url = f"/admin/reports/{report}"
        csrf = login(client)
        assert client.post(url + "/select", headers=csrf).status_code == 200
        assert client.post("/admin/batches/start", headers=csrf).status_code == 201
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = client.get(url + "/results").json().get("current_result")
            if result:
                break
            time.sleep(.05)
        assert result and len(result["detections"]) == 2

    assert not client.app.state.worker_shutdown_timed_out
    expected = inventory(source)
    shutil.copytree(source, backup)
    assert inventory(backup) == expected
    shutil.copytree(backup, restored)
    assert inventory(restored) == expected
    with sqlite3.connect(restored / "db.sqlite") as db:
        assert db.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert not db.execute("pragma foreign_key_check").fetchall()
        assert db.execute("select id from reports").fetchall() == [(report,)]
    db.close()
    with TestClient(application(restored)) as client:
        assert client.get(url + "/media").status_code == 401
        login(client)
        assert client.get(url + "/results").json()["current_result"] == result
        media = client.get(url + "/media").content
        assert media == video
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", "pipe:0",
                        "-f", "null", "-"], input=media, timeout=15, check=True)
        assert len(result["evidence_frames"]) == 2
        for frame in result["evidence_frames"]:
            raw = client.get(url + "/evidence/" + frame["evidence_ref"]).content
            with Image.open(BytesIO(raw)) as image:
                image.load()
    assert inventory(backup) == inventory(source) == expected


def test_demo_isolation(monkeypatch):
    from scripts.demo_fixture import isolate
    import os
    monkeypatch.setenv("POTHOLE_DATABASE_PATH", "sentinel")
    isolate()
    assert "POTHOLE_DATABASE_PATH" not in os.environ
