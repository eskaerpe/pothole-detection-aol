import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(*args):
    return subprocess.run([sys.executable, '-I', str(ROOT / 'scripts' / 'seed_priority_demo.py'), *args],
                          capture_output=True, text=True, timeout=60)


def test_seed_script_adds_once_and_refuses_silent_repeat(tmp_path):
    db = tmp_path / 'db.sqlite'
    first = _run('--db', str(db))
    assert first.returncode == 0 and 'Jl. Merdeka' in first.stdout
    again = _run('--db', str(db))
    assert again.returncode != 0 and 'sudah ada' in (again.stderr + again.stdout)
    forced = _run('--db', str(db), '--force')
    assert forced.returncode == 0 and 'tidak ada yang ditambahkan' in forced.stdout
