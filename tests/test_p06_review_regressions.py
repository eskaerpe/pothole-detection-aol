import sqlite3
import subprocess

import pytest

from app.video_processing import VideoError, VideoLimits, sample_video_time

from app.attempt_publication import AttemptBundleWriter
from app.publication_reconciliation import inventory_publication


@pytest.mark.parametrize('failed_query', ['attempt_manifests', 'reports'])
def test_inventory_fails_closed_on_database_operational_error(tmp_path, failed_query):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query):
            if failed_query in query:
                raise sqlite3.OperationalError('database is locked')
            return self

        def fetchall(self):
            return []

    class Store:
        def connect(self):
            return Connection()

    with pytest.raises(sqlite3.OperationalError, match='database is locked'):
        inventory_publication(tmp_path, Store())


@pytest.mark.parametrize('frame_count', [4, 300])
def test_over_source_cap_rejects_before_selected_stream(tmp_path, monkeypatch, frame_count):
    import app.video_processing as video_processing

    path = tmp_path / 'many-frames.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    f'testsrc=size=32x24:rate=100:duration={frame_count / 100}',
                    '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p',
                    str(path)], check=True)
    real_popen = subprocess.Popen
    children = []
    stream_calls = []

    def record_process(args, **kwargs):
        child = real_popen(args, **kwargs)
        children.append((args, child))
        return child

    monkeypatch.setattr(video_processing.subprocess, 'Popen', record_process)
    monkeypatch.setattr(video_processing, '_stream_selected',
                        lambda *args, **kwargs: stream_calls.append((args, kwargs)))
    frames = []
    with pytest.raises(VideoError, match='^source frame limit exceeded$'):
        sample_video_time(path, VideoLimits(2_000_000, 5, 64, 64, 10, 1, 10),
                          0.01, frames.append, max_source_frames=3)
    assert not stream_calls
    assert not frames
    assert len(children) == 2
    command, _ = children[1]
    assert command[command.index('-vf') + 1] == 'trim=end_frame=4,showinfo'
    assert command[command.index('-frames:v') + 1] == '4'
    for _, child in children:
        assert child.returncode == 0
        assert child.stdout.closed and child.stderr.closed


@pytest.mark.parametrize('failure', ['open', 'final', 'staging', 'bundles', 'root'])
def test_post_rename_failure_preserves_bundle_on_discard(tmp_path, monkeypatch, failure):
    import app.attempt_publication as publication

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with AttemptBundleWriter(root, 'a1', max_bytes=1024) as writer:
        frame = writer.add_frame(b'evidence')
        writer.seal()
        original_open = publication._open_private_dir
        original_fsync = publication.os.fsync
        final_fd = []

        def injected_open(*args, **kwargs):
            if failure == 'open':
                raise OSError('injected open failure')
            fd = original_open(*args, **kwargs)
            final_fd.append(fd)
            return fd

        def injected_fsync(fd):
            targets = {'staging': writer._staging_parent, 'bundles': writer._bundles_fd,
                       'root': writer._root_fd}
            if (failure == 'final' and final_fd and fd == final_fd[0]) or (
                    failure in targets and fd == targets[failure]):
                raise OSError('injected fsync failure')
            return original_fsync(fd)

        monkeypatch.setattr(publication, '_open_private_dir', injected_open)
        monkeypatch.setattr(publication.os, 'fsync', injected_fsync)
        with pytest.raises(OSError, match='injected'):
            writer.finalize()
        writer.discard()
        bundle = root / 'bundles' / writer._token
        assert (bundle / frame).read_bytes() == b'evidence'
        assert (bundle / publication.MANIFEST_NAME).is_file()


def test_finalize_fsyncs_both_rename_parents(tmp_path, monkeypatch):
    import app.attempt_publication as publication

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    with AttemptBundleWriter(root, 'a1', max_bytes=1024) as writer:
        writer.seal()
        synced = []
        original = publication.os.fsync

        def record(fd):
            synced.append(fd)
            return original(fd)

        monkeypatch.setattr(publication.os, 'fsync', record)
        writer.finalize()
        assert writer._staging_parent in synced
        assert writer._bundles_fd in synced
