import io
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.storage_quota import QuotaUnavailable, StorageRuntime


def test_upload_and_evidence_share_one_authority(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    entered = threading.Event()
    release = threading.Event()
    class BlockingStream(io.BytesIO):
        def read(self, size=-1):
            entered.set()
            assert release.wait(5)
            return super().read(size)

    with StorageRuntime(root, max_storage_bytes=10, max_entries=20,
                        max_upload_bytes=5, max_evidence_bytes=10) as runtime:
        monkeypatch.setattr(runtime.upload, '_validate', lambda _: None)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(runtime.upload.save, BlockingStream(b'12345'), lambda _: None)
            assert entered.wait(5)
            with pytest.raises(QuotaUnavailable):
                runtime.evidence.save(b'123456')
            release.set()
            ref = future.result(timeout=5)
        with runtime.upload.open(ref) as source:
            assert source.read() == b'12345'
