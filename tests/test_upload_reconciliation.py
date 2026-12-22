import io
import os
import sqlite3
import tempfile
import threading

import pytest

from app.batch_store import BatchStore
from app.private_upload import PrivateUploadStore
from app.upload_reconciliation import inventory, verify_ppm_bytes


@pytest.mark.parametrize(('data', 'expected'), [
    (b'P6\n' + b'9' * 5000 + b' 1\n255\nabc', False),
    (b'P6\n0 1\n255\n', False),
    (b'P6\n1 -1\n255\nabc', False),
    (b'P6\n1 1\n255\nab', False),
    (b'P6\n1 1\n255\nabcd', False),
    (b'P6\n1 1\n255\nabc', True),
])
def test_ppm_validation_is_bounded_and_exact(data, expected):
    assert verify_ppm_bytes(data) is expected


def setup_store(tmp_path):
    db = tmp_path / 'db.sqlite'
    BatchStore(db).initialize()
    root = tmp_path / 'private'
    store = PrivateUploadStore(root, max_bytes=1000)
    store._validate = lambda path: None
    return db, store


def test_interrupted_publication_is_inspectable_without_changes(tmp_path):
    db, store = setup_store(tmp_path)
    ref = 'a' * 64
    temp = store.root / '.upload-abcdefgh'
    temp.write_bytes(b'video')
    temp.chmod(0o600)
    os.link(temp, store.root / ref)
    unrelated = store.root / 'personal.txt'
    unrelated.write_text('private')
    before = {p.name: p.read_bytes() for p in store.root.iterdir()}
    result = inventory(store.root, db)
    assert [item['name'] for item in result['unreferenced_final']] == [ref]
    assert [item['name'] for item in result['temporary']] == [temp.name]
    assert result['unreferenced_final'][0]['inode'] == result['temporary'][0]['inode']
    assert 'personal.txt' not in str(result)
    assert {p.name: p.read_bytes() for p in store.root.iterdir()} == before
    assert 'in-flight' in result['warning']
    assert result['recovery_guidance']


def test_incoming_crash_artifact_is_inventoried_without_changes(tmp_path):
    db, store = setup_store(tmp_path)
    with tempfile.NamedTemporaryFile(prefix='.incoming-', dir=store.root, delete=False) as incoming:
        incoming.write(b'partial private video')
        incoming_path = store.root / os.path.basename(incoming.name)
    (store.root / '.incoming-abcdefgh').symlink_to(incoming_path)
    (store.root / '.incoming-invalid-name').write_text('unrelated')
    before = incoming_path.stat()

    result = inventory(store.root, db)

    assert [item['name'] for item in result['temporary']] == [incoming_path.name]
    assert result['temporary'][0]['inode'] == before.st_ino
    assert result['temporary'][0]['size'] == before.st_size
    assert incoming_path.read_bytes() == b'partial private video'
    assert incoming_path.stat() == before
    assert (store.root / '.incoming-abcdefgh').is_symlink()
    assert (store.root / '.incoming-invalid-name').read_text() == 'unrelated'


def test_concurrent_upload_is_not_declared_an_orphan(tmp_path):
    db, store = setup_store(tmp_path)
    entered, release = threading.Event(), threading.Event()
    errors = []
    def persist(ref):
        entered.set()
        assert release.wait(10)
        BatchStore(db).add_report('report', video_storage_key=ref)
    def upload():
        try:
            store.save(io.BytesIO(b'video'), persist)
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=upload)
    thread.start()
    try:
        assert entered.wait(10)
        result = inventory(store.root, db)
        assert len(result['unreferenced_final']) == 1
        assert 'in-flight' in result['warning']
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert not errors
    assert inventory(store.root, db)['unreferenced_final'] == []


def test_ignores_symlinks_and_nonmatching_files_and_reports_missing(tmp_path):
    db, store = setup_store(tmp_path)
    ref = 'b' * 64
    BatchStore(db).add_report('report', video_storage_key=ref)
    (store.root / ('c' * 64)).symlink_to(tmp_path / 'secret')
    (store.root / '.upload-too-long-name').write_text('other')
    result = inventory(store.root, db)
    assert result['missing_references'] == [ref]
    assert result['unreferenced_final'] == []
    assert result['temporary'] == []


def test_rejects_insecure_root_and_missing_database(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    root.chmod(0o755)
    with pytest.raises(ValueError):
        inventory(root, tmp_path / 'absent.sqlite')
    root.chmod(0o700)
    with pytest.raises(sqlite3.OperationalError):
        inventory(root, tmp_path / 'absent.sqlite')
    assert not (tmp_path / 'absent.sqlite').exists()
