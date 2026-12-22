"""Focused tests for attempt-scoped evidence bundles and sealed manifests.

These tests exercise the pure publication primitives in
``app.attempt_publication``: canonical manifests, exclusive staging writes,
seal/fsync ordering, no-replace finalization and quota admission.
"""

import errno
import hashlib
import json
import os
import stat
import sys

import pytest

from app.attempt_publication import (
    AttemptBundleWriter,
    AttemptManifest,
    BundleReader,
    ManifestFile,
    PublicationError,
    PublicationUnsupported,
    bundle_token,
)
from app.storage_quota import QuotaCoordinator, QuotaUnavailable


PPM = b'P6\n1 1\n255\n\x01\x02\x03'


def _private_root(tmp_path, name='private'):
    root = tmp_path / name
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    return root


def _file(file_id='a' * 64, length=len(PPM), sha=None, frame_index=0):
    return ManifestFile(
        file_id=file_id,
        byte_length=length,
        sha256=sha or hashlib.sha256(PPM).hexdigest(),
        frame_index=frame_index,
    )


# Canonical manifest

def test_manifest_bytes_are_canonical_and_digest_is_sha256():
    manifest = AttemptManifest('a1', (_file(), _file('b' * 64, frame_index=1)))
    data = manifest.to_bytes()
    assert data == json.dumps(
        {
            'attempt_id': 'a1',
            'files': [
                {'byte_length': len(PPM), 'file_id': 'a' * 64,
                 'frame_index': 0, 'sha256': hashlib.sha256(PPM).hexdigest()},
                {'byte_length': len(PPM), 'file_id': 'b' * 64,
                 'frame_index': 1, 'sha256': hashlib.sha256(PPM).hexdigest()},
            ],
            'version': 1,
        },
        sort_keys=True, separators=(',', ':'),
    ).encode('ascii')
    assert manifest.digest == hashlib.sha256(data).hexdigest()


def test_manifest_parses_its_own_bytes_and_rejects_identity_mismatch():
    manifest = AttemptManifest('a1', (_file(),))
    parsed = AttemptManifest.parse(manifest.to_bytes(), expected_attempt_id='a1')
    assert parsed == manifest
    with pytest.raises(PublicationError):
        AttemptManifest.parse(manifest.to_bytes(), expected_attempt_id='a2')


@pytest.mark.parametrize('kwargs,duplicate', [
    ({'file_id': 'A' * 64}, False),          # uppercase hex
    ({'file_id': 'a' * 63}, False),          # short id
    ({'length': 0}, False),                  # empty file
    ({'sha': 'z' * 64}, False),              # non-hex digest
    ({'frame_index': -1}, False),            # negative frame
    ({}, True),                              # duplicate ids
])
def test_manifest_rejects_invalid_files(kwargs, duplicate):
    with pytest.raises(PublicationError):
        if duplicate:
            AttemptManifest('a1', (_file(), _file()))
        else:
            AttemptManifest('a1', (_file(**kwargs),))


def test_manifest_parse_rejects_noncanonical_and_unknown_fields():
    good = json.loads(AttemptManifest('a1', (_file(),)).to_bytes())
    with pytest.raises(PublicationError):
        AttemptManifest.parse(json.dumps(good).encode('ascii'))
    extra = dict(good, extra=1)
    with pytest.raises(PublicationError):
        AttemptManifest.parse(
            json.dumps(extra, sort_keys=True, separators=(',', ':')).encode('ascii'))
    bad_version = dict(good, version=2)
    with pytest.raises(PublicationError):
        AttemptManifest.parse(
            json.dumps(bad_version, sort_keys=True, separators=(',', ':')).encode('ascii'))


def test_manifest_parse_rejects_non_utf8_and_oversized_documents():
    with pytest.raises(PublicationError):
        AttemptManifest.parse(b'\xff\xfe')
    with pytest.raises(PublicationError):
        AttemptManifest.parse(b'{' + b' ' * 200_000 + b'}')


def test_bundle_token_is_attempt_bound_opaque_and_stable():
    first = bundle_token('a1')
    assert first == bundle_token('a1')
    assert first != bundle_token('a2')
    assert len(first) == 32 and set(first) <= set('0123456789abcdef')


# Writer staging, seal and finalize

def test_writer_stages_privately_seals_manifest_and_finalizes(tmp_path):
    root = _private_root(tmp_path)
    with AttemptBundleWriter(root, 'a1', max_bytes=len(PPM) + 1) as writer:
        file_id = writer.add_frame(PPM, frame_index=0)
        assert file_id == 'a' * 64 or len(file_id) == 64
        staging = root / 'staging' / bundle_token('a1')
        assert staging.is_dir()
        assert stat.S_IMODE(staging.stat().st_mode) == 0o700
        staged = staging / file_id
        assert stat.S_IMODE(staged.stat().st_mode) == 0o600
        manifest = writer.seal()
        assert manifest.files[0].sha256 == hashlib.sha256(PPM).hexdigest()
        assert (staging / 'manifest.json').read_bytes() == manifest.to_bytes()
        assert writer.read(file_id) == PPM
        final = writer.finalize()
        assert final == bundle_token('a1')
        assert not staging.exists()
        target = root / 'bundles' / final
        assert (target / 'manifest.json').read_bytes() == manifest.to_bytes()
        assert (target / file_id).read_bytes() == PPM
        assert writer.read(file_id) == PPM
        with pytest.raises(PublicationError):
            writer.finalize()


def test_writer_rejects_unsupported_byte_inputs_and_unsealed_reads(tmp_path):
    root = _private_root(tmp_path)
    writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))
    try:
        with pytest.raises(PublicationError):
            writer.add_frame(b'')
        with pytest.raises(PublicationError):
            writer.add_frame(PPM + b'x')
        with pytest.raises(PublicationError):
            writer.add_frame('not-bytes')
        with pytest.raises(PublicationError):
            writer.finalize()
        file_id = writer.add_frame(PPM)
        with pytest.raises(PublicationError):
            writer.read(file_id)  # not sealed yet
    finally:
        writer.close()


def test_writer_fails_closed_when_final_target_already_exists(tmp_path):
    root = _private_root(tmp_path)
    (root / 'bundles').mkdir(mode=0o700)
    target = root / 'bundles' / bundle_token('a1')
    target.mkdir()
    marker = target / 'keep'
    marker.write_bytes(b'do-not-touch')
    writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))
    try:
        writer.add_frame(PPM)
        writer.seal()
        with pytest.raises(PublicationError):
            writer.finalize()
    finally:
        writer.close()
    assert marker.read_bytes() == b'do-not-touch'
    assert (root / 'staging' / bundle_token('a1')).is_dir()


def test_writer_retains_staging_when_no_replace_rename_unsupported(tmp_path, monkeypatch):
    import app.attempt_publication as module

    root = _private_root(tmp_path)
    writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))
    try:
        writer.add_frame(PPM)
        writer.seal()

        def unsupported(*args, **kwargs):
            raise PublicationUnsupported('no-replace rename unsupported')

        monkeypatch.setattr(module, '_rename_noreplace', unsupported)
        with pytest.raises(PublicationUnsupported):
            writer.finalize()
    finally:
        writer.close()
    assert (root / 'staging' / bundle_token('a1')).is_dir()
    assert not (root / 'bundles' / bundle_token('a1')).exists()


def test_writer_fsync_order_is_files_then_manifest_then_directory(tmp_path, monkeypatch):
    import app.attempt_publication as module

    root = _private_root(tmp_path)
    calls = []
    real_fsync = os.fsync

    def recording_fsync(fd):
        info = os.fstat(fd)
        calls.append('dir' if stat.S_ISDIR(info.st_mode) else 'file')
        return real_fsync(fd)

    monkeypatch.setattr(module.os, 'fsync', recording_fsync)
    writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))
    try:
        writer.add_frame(PPM, frame_index=0)
        writer.seal()
        writer.finalize()
    finally:
        writer.close()
    # file, manifest file, staging directory, final directory + parent, bundles dir
    assert calls[0] == 'file'
    assert calls[1] == 'file'
    assert calls[2] == 'dir'
    assert calls.count('file') == 2
    assert calls.count('dir') >= 3


def test_reader_verifies_exact_bytes_and_rejects_escapes(tmp_path):
    root = _private_root(tmp_path)
    with AttemptBundleWriter(root, 'a1', max_bytes=len(PPM)) as writer:
        file_id = writer.add_frame(PPM, frame_index=0)
        manifest = writer.seal()
        storage_dir = writer.finalize()
    reader = BundleReader(root, storage_dir, max_bytes=len(PPM))
    entry = manifest.files[0]
    assert reader.read(file_id, byte_length=entry.byte_length,
                       sha256=entry.sha256) == PPM
    with pytest.raises(PublicationError):
        reader.read(file_id, byte_length=entry.byte_length, sha256='0' * 64)
    with pytest.raises(PublicationError):
        reader.read(file_id, byte_length=len(PPM) + 1, sha256=entry.sha256)
    with pytest.raises(PublicationError):
        reader.read('../manifest.json', byte_length=1, sha256=entry.sha256)
    with pytest.raises(PublicationError):
        BundleReader(root, '../etc', max_bytes=len(PPM))
    # Symlink swapped in after commit must fail closed.
    target = root / 'bundles' / storage_dir
    outside = tmp_path / 'outside.ppm'
    outside.write_bytes(PPM)
    (target / file_id).unlink()
    os.symlink(outside, target / file_id)
    with pytest.raises(PublicationError):
        reader.read(file_id, byte_length=entry.byte_length, sha256=entry.sha256)


def test_reader_detects_same_length_tampering(tmp_path):
    root = _private_root(tmp_path)
    with AttemptBundleWriter(root, 'a1', max_bytes=len(PPM)) as writer:
        file_id = writer.add_frame(PPM, frame_index=0)
        manifest = writer.seal()
        storage_dir = writer.finalize()
    tampered = b'P6\n1 1\n255\n\x01\x02\x04'  # valid PPM, same length
    (root / 'bundles' / storage_dir / file_id).write_bytes(tampered)
    os.chmod(root / 'bundles' / storage_dir / file_id, 0o600)
    reader = BundleReader(root, storage_dir, max_bytes=len(PPM))
    with pytest.raises(PublicationError):
        reader.read(file_id, byte_length=len(tampered),
                    sha256=manifest.files[0].sha256)


# Quota admission

def test_writer_reserves_quota_per_file_and_manifest(tmp_path):
    root = _private_root(tmp_path)
    coordinator = QuotaCoordinator(root, max_bytes=10_000, max_entries=100)
    try:
        writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM), quota=coordinator)
        try:
            writer.add_frame(PPM)
            writer.seal()
            writer.finalize()
        finally:
            writer.close()
        assert coordinator._reserved == 0
    finally:
        coordinator.close()


def test_writer_releases_reservation_when_quota_is_exhausted(tmp_path):
    root = _private_root(tmp_path)
    coordinator = QuotaCoordinator(root, max_bytes=len(PPM) + 8, max_entries=100)
    try:
        writer = AttemptBundleWriter(root, 'a1', max_bytes=len(PPM), quota=coordinator)
        try:
            writer.add_frame(PPM)
            with pytest.raises(QuotaUnavailable):
                writer.add_frame(PPM, frame_index=1)
        finally:
            writer.close()
        assert coordinator._reserved == 0
    finally:
        coordinator.close()


def test_writer_requires_private_root(tmp_path):
    root = tmp_path / 'loose'
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    with pytest.raises(PublicationError):
        AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))


def test_writer_rejects_symlinked_layout_directories(tmp_path):
    root = _private_root(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir(mode=0o700)
    os.symlink(outside, root / 'staging')
    with pytest.raises(PublicationError):
        AttemptBundleWriter(root, 'a1', max_bytes=len(PPM))
