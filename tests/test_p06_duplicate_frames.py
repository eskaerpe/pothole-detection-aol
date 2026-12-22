import os

import pytest

from app.attempt_publication import AttemptBundleWriter, BundleReader, PublicationError, bundle_token


PPM = b'P6\n1 1\n255\n\x01\x02\x03'


def test_identical_frame_bytes_keep_distinct_frame_identity(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    with AttemptBundleWriter(root, 'attempt-duplicate', max_bytes=1024) as writer:
        first = writer.add_frame(PPM, frame_index=0)
        second = writer.add_frame(PPM, frame_index=1)
        assert first != second
        manifest = writer.seal()
        assert manifest.files[0].sha256 == manifest.files[1].sha256
        writer.finalize()
    with BundleReader(root, bundle_token('attempt-duplicate'), max_bytes=1024) as reader:
        assert reader.read(first, byte_length=len(PPM), sha256=manifest.by_id(first).sha256) == PPM
        assert reader.read(second, byte_length=len(PPM), sha256=manifest.by_id(second).sha256) == PPM


def test_duplicate_frame_index_rejected(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with AttemptBundleWriter(root, 'attempt-duplicate-index', max_bytes=1024) as writer:
        writer.add_frame(PPM, frame_index=0)
        with pytest.raises(PublicationError):
            writer.add_frame(PPM + b'x', frame_index=0)
