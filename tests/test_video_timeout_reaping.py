"""Real children must be terminated and reaped after a processing deadline."""
import os
import select
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

import app.video_processing as video_processing


@pytest.mark.parametrize('operation', ['bounded', 'stream'])
def test_ready_child_is_killed_and_reaped_on_timeout(tmp_path, monkeypatch, operation):
    real_popen = subprocess.Popen
    children = []
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(video_processing, 'time', SimpleNamespace(monotonic=lambda: clock.now))

    def ready_child(args, **kwargs):
        child = real_popen(
            [sys.executable, '-c', "import os,time; os.write(1,b'R'); time.sleep(30)"],
            **kwargs,
        )
        children.append(child)
        readable, _, _ = select.select([child.stdout], [], [], 5)
        assert readable, 'child did not report readiness'
        assert os.read(child.stdout.fileno(), 1) == b'R'
        assert child.poll() is None
        clock.now = 2.0
        return child

    monkeypatch.setattr(video_processing.subprocess, 'Popen', ready_child)
    delivered = []
    try:
        with (tmp_path / 'input').open('wb+') as source:
            with pytest.raises(video_processing.VideoError, match='^video processing timeout$'):
                if operation == 'bounded':
                    video_processing._run_bounded(['unused'], 1.0, 1024, 1024)
                else:
                    video_processing._stream_selected(
                        source.fileno(), None, 1.0, 'unused', 1, 1, [0], [0], delivered.append
                    )
        assert delivered == []
        assert len(children) == 1
        child = children[0]
        assert child.returncode == -signal.SIGKILL
        assert child.stdout.closed
        assert child.stderr.closed
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait()
            child.stdout.close()
            child.stderr.close()
