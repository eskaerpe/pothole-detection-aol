import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest import mock

from app.private_evidence import PrivateEvidenceStore
from app.storage_quota import QuotaCoordinator, QuotaUnavailable


class QuotaEvidenceTests(unittest.TestCase):
    def test_shared_reservation_blocks_concurrent_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            with QuotaCoordinator(root, max_bytes=5, max_entries=10) as quota:
                with PrivateEvidenceStore(root, max_bytes=8, quota=quota) as first, \
                     PrivateEvidenceStore(root, max_bytes=8, quota=quota) as second:
                    entered = threading.Event()
                    release = threading.Event()
                    original_write = os.write
                    def blocked_write(fd, data):
                        entered.set()
                        if not release.wait(5):
                            raise TimeoutError('writer not released')
                        return original_write(fd, data)
                    errors = []
                    def save():
                        try:
                            first.save(b'12345')
                        except Exception as exc:
                            errors.append(exc)
                    with mock.patch('app.private_evidence.os.write', side_effect=blocked_write):
                        thread = threading.Thread(target=save)
                        thread.start()
                        try:
                            self.assertTrue(entered.wait(5))
                            with self.assertRaises(QuotaUnavailable):
                                second.save(b'x')
                        finally:
                            release.set()
                            thread.join(5)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(errors, [])

    def test_exact_reservation_and_existing_usage(self):
        with tempfile.TemporaryDirectory() as root:
            with QuotaCoordinator(root, max_bytes=5, max_entries=10) as quota:
                with PrivateEvidenceStore(root, max_bytes=8, quota=quota) as store:
                    ref = store.save(b'12345')
                    self.assertEqual(store.read(ref), b'12345')
                    with self.assertRaises(QuotaUnavailable):
                        store.save(b'x')

    def test_wrong_root_rejected_without_writing(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            with QuotaCoordinator(other, max_bytes=8, max_entries=10) as quota:
                with PrivateEvidenceStore(root, max_bytes=8, quota=quota) as store:
                    with self.assertRaises(ValueError):
                        store.save(b'x')
                    self.assertEqual(list(Path(root).iterdir()), [])
                    self.assertEqual(list(Path(other).iterdir()), [])

    def test_write_failure_releases_reservation_and_removes_partial_file(self):
        with tempfile.TemporaryDirectory() as root:
            with QuotaCoordinator(root, max_bytes=5, max_entries=10) as quota:
                with PrivateEvidenceStore(root, max_bytes=8, quota=quota) as store:
                    with mock.patch('app.private_evidence.os.write', side_effect=OSError('failed')):
                        with self.assertRaises(OSError):
                            store.save(b'12345')
                    self.assertEqual(list(Path(root).iterdir()), [])
                    self.assertEqual(store.read(store.save(b'12345')), b'12345')


class PrivateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = PrivateEvidenceStore(self.root, max_bytes=8)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_hardlinked_file_is_rejected(self):
        ref = self.store.save(b'frame')
        os.link(self.root / ref, self.root / 'alias')
        with self.assertRaises(ValueError):
            self.store.read(ref)

    def test_root_remains_pinned_after_path_replacement(self):
        moved = self.root.with_name(self.root.name + '-moved')
        self.root.rename(moved)
        self.root.mkdir(mode=0o700)
        try:
            ref = self.store.save(b'frame')
            self.assertEqual(self.store.read(ref), b'frame')
            self.assertTrue((moved / ref).exists())
            self.assertFalse((self.root / ref).exists())
        finally:
            for path in moved.iterdir():
                path.unlink()
            moved.rmdir()

    def test_failed_write_does_not_remove_replacement(self):
        ref = 'a' * 64
        def replace_then_fail(fd, data):
            (self.root / ref).unlink()
            (self.root / ref).write_bytes(b'other')
            raise OSError('disk full')
        with mock.patch('app.private_evidence.secrets.token_hex', return_value=ref), \
             mock.patch('app.private_evidence.os.write', side_effect=replace_then_fail):
            with self.assertRaises(OSError):
                self.store.save(b'frame')
        self.assertEqual((self.root / ref).read_bytes(), b'other')

    def test_fsync_failure_does_not_return_reference(self):
        with mock.patch('app.private_evidence.os.fsync', side_effect=OSError('sync failed')):
            with self.assertRaises(OSError):
                self.store.save(b'frame')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_token_failure_closes_duplicated_root(self):
        duplicated = []
        real_dup = os.dup

        def capture_dup(fd):
            duplicated.append(real_dup(fd))
            return duplicated[-1]

        with mock.patch('app.private_evidence.os.dup', side_effect=capture_dup), \
             mock.patch('app.private_evidence.secrets.token_hex', side_effect=OSError('random failure')):
            with self.assertRaisesRegex(OSError, 'random failure'):
                self.store.save(b'frame')
        self.assertEqual(len(duplicated), 1)
        root_fd = duplicated[0]
        try:
            with self.assertRaises(OSError):
                os.fstat(root_fd)
        finally:
            try:
                os.close(root_fd)
            except OSError:
                pass
        self.assertEqual(list(self.root.iterdir()), [])

    def test_directory_fsync_failure_cleans_file(self):
        with mock.patch('app.private_evidence.os.fsync', side_effect=[None, OSError('directory sync failed')]) as sync:
            with self.assertRaisesRegex(OSError, 'directory sync failed'):
                self.store.save(b'frame')
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_success_syncs_file_and_directory(self):
        with mock.patch('app.private_evidence.os.fsync', wraps=os.fsync) as sync:
            self.store.save(b'frame')
        self.assertEqual(sync.call_count, 2)

    def test_close_rejects_further_operations(self):
        self.store.close()
        self.store.close()
        with self.assertRaises(ValueError):
            self.store.save(b'frame')
        with self.assertRaises(ValueError):
            self.store.read('a' * 64)

    def test_save_read_opaque_and_private(self):
        ref = self.store.save(b'frame')
        self.assertRegex(ref, r'^[0-9a-f]{64}$')
        self.assertEqual(self.store.read(ref), b'frame')
        self.assertEqual(stat.S_IMODE((self.root / ref).stat().st_mode), 0o600)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_reject_invalid_data_without_artifacts(self):
        for data in (b'', b'123456789', 'frame', bytearray(b'frame')):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.store.save(data)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_bad_references_and_symlinks(self):
        for ref in ('../x', 'A' * 64, '', None):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.store.read(ref)
        (self.root / ('a' * 64)).symlink_to('/etc/passwd')
        with self.assertRaises(OSError):
            self.store.read('a' * 64)

    def test_failure_cleans_partial_file(self):
        with mock.patch('app.private_evidence.os.write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.store.save(b'frame')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_root_and_existing_file_permissions(self):
        os.chmod(self.root, 0o755)
        with self.assertRaises(ValueError):
            PrivateEvidenceStore(self.root, max_bytes=8)
        os.chmod(self.root, 0o700)
        ref = self.store.save(b'frame')
        os.chmod(self.root / ref, 0o644)
        with self.assertRaises(ValueError):
            self.store.read(ref)

    def test_read_rejects_oversized_existing_file(self):
        ref = 'b' * 64
        path = self.root / ref
        path.write_bytes(b'123456789')
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            self.store.read(ref)


if __name__ == '__main__':
    unittest.main()
