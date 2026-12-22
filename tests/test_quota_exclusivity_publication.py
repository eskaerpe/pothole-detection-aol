import io
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError

import pytest

from app.storage_quota import QuotaCoordinator, QuotaUnavailable, StorageRuntime


def test_root_exclusive_across_processes_and_released(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    code = """import sys
from app.storage_quota import QuotaCoordinator, QuotaUnavailable
try:
    q = QuotaCoordinator(sys.argv[1], max_bytes=100, max_entries=10)
except QuotaUnavailable:
    sys.exit(42)
q.close()
"""
    with QuotaCoordinator(root, max_bytes=100, max_entries=10):
        result = subprocess.run([sys.executable, '-c', code, str(root)], check=False)
        assert result.returncode == 42
        assert list(root.iterdir()) == []
    assert subprocess.run([sys.executable, '-c', code, str(root)], check=False).returncode == 0


def test_inventory_waits_for_upload_publication(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    linked = threading.Event()
    release = threading.Event()
    original = os.link

    def paused_link(*args, **kwargs):
        original(*args, **kwargs)
        linked.set()
        assert release.wait(5)

    with StorageRuntime(root, max_storage_bytes=100, max_entries=10,
                        max_upload_bytes=10, max_evidence_bytes=10) as runtime:
        monkeypatch.setattr(runtime.upload, '_validate', lambda _: None)
        monkeypatch.setattr(os, 'link', paused_link)
        with ThreadPoolExecutor(max_workers=2) as pool:
            upload = pool.submit(runtime.upload.save, io.BytesIO(b'video'), lambda _: None)
            try:
                assert linked.wait(5)
                evidence = pool.submit(runtime.evidence.save, b'evidence')
                # Admission cannot inspect the two-link intermediate state.
                with pytest.raises(TimeoutError):
                    evidence.result(timeout=0.2)
            finally:
                release.set()
            upload.result(timeout=5)
            evidence.result(timeout=5)
