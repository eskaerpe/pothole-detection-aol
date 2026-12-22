from types import SimpleNamespace

import pytest

from app.attempt_publication import AttemptBundleWriter, ensure_layout
from app.storage_quota import QuotaUnavailable, StorageRuntime


def test_bundle_fails_before_file_creation_on_exhausted_space(tmp_path, monkeypatch):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    runtime = StorageRuntime(root, max_storage_bytes=100_000, max_entries=100,
                             max_upload_bytes=10_000, max_evidence_bytes=10_000)
    try:
        with AttemptBundleWriter(root, 'attempt', max_bytes=10_000, quota=runtime.quota) as writer:
            monkeypatch.setattr('app.attempt_publication.os.fstatvfs',
                                lambda fd: SimpleNamespace(f_bavail=0, f_frsize=4096))
            with pytest.raises(QuotaUnavailable):
                writer.add_frame(b'frame', frame_index=0)
            assert not list((root / 'staging' / writer._token).iterdir())
    finally:
        runtime.close()
