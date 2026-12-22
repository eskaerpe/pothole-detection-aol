"""Controlled decoder failures exercise streaming cleanup without ffmpeg or a GPU."""
import os
import subprocess
import sys
import time

import pytest

import app.video_processing as video_processing


@pytest.mark.parametrize(
    'program,timeout,error,expected',
    [
        ("import time; time.sleep(30)", 0.5,
         'video processing timeout', []),
        ("import os; data=b'x'*65536\nwhile True: os.write(2,data)", 5,
         'video output limit exceeded', []),
        ("import os; os.write(1,b'abcdefghi')", 5,
         'decoded frame count mismatch', [(0, 0, b'abc'), (1, 1000, b'def')]),
        ("import os; os.write(1,b'abc')", 5,
         'video decode failed or frame count mismatch', [(0, 0, b'abc')]),
        ("import os; os.write(1,b'abcdefg')", 5,
         'video decode failed or frame count mismatch', [(0, 0, b'abc'), (1, 1000, b'def')]),
        ("import os,sys; os.write(1,b'abcdef'); sys.exit(7)", 5,
         'video decode failed or frame count mismatch', [(0, 0, b'abc'), (1, 1000, b'def')]),
    ],
    ids=['stalled-decoder', 'stderr-flood', 'extra-frame', 'missing-frame',
         'partial-trailing-frame', 'late-nonzero-exit'],
)
def test_stream_failure_callbacks_and_process_cleanup(tmp_path, monkeypatch, program, timeout,
                                                       error, expected):
    real_popen = subprocess.Popen
    children = []

    def controlled_decoder(args, **kwargs):
        child = real_popen([sys.executable, '-c', program], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(video_processing.subprocess, 'Popen', controlled_decoder)
    delivered = []

    def callback(frame):
        delivered.append((frame.metadata.index, frame.metadata.timestamp_ms, frame.rgb))

    try:
        with (tmp_path / 'input').open('wb+') as source:
            with pytest.raises(video_processing.VideoError, match=f'^{error}$'):
                video_processing._stream_selected(source.fileno(), None, time.monotonic() + timeout,
                                                  'unused', 1, 1, [0, 1], [0, 1], callback)
        assert delivered == expected
        assert len(children) == 1
        child = children[0]
        assert child.returncode is not None
        assert child.stdout.closed
        assert child.stderr.closed
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait()
            if child.stdout is not None:
                child.stdout.close()
            if child.stderr is not None:
                child.stderr.close()
