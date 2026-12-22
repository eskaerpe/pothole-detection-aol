#!/usr/bin/env python3
"""Freeze a content manifest of the P07 candidate and verify it is unchanged.

Usage:
  python scripts/freeze_p07_snapshot.py write   # create acceptance-evidence/final-snapshot.json
  python scripts/freeze_p07_snapshot.py verify  # compare tree against the frozen manifest
"""
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "acceptance-evidence" / "final-snapshot.json"
EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", ".git", "acceptance-evidence", "node_modules", ".venv", "venv"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".log"}
EXCLUDE_FILES = {".DS_Store"}


def iter_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for name in sorted(filenames):
            if name in EXCLUDE_FILES:
                continue
            p = Path(dirpath) / name
            rel = p.relative_to(ROOT).as_posix()
            if any(rel.endswith(s) for s in EXCLUDE_SUFFIX):
                continue
            if rel.startswith("acceptance-evidence/"):
                continue
            yield p, rel


def digest(p):
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree():
    files = {}
    for p, rel in iter_files():
        files[rel] = {"sha256": digest(p), "bytes": p.stat().st_size}
    return files


def version(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (out.stdout or out.stderr).strip().splitlines()[0]
    except Exception as exc:  # pragma: no cover - diagnostics only
        return f"unavailable: {exc}"


def write():
    files = tree()
    doc = {
        "kind": "p07-final-snapshot",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candidate_root": str(ROOT),
        "vcs": "not-a-git-repository (no commit possible from candidate)",
        "host": {"platform": platform.platform(), "node": version(["node", "--version"])},
        "interpreter": sys.executable,
        "versions": {
            "python": platform.python_version(),
            "pytest": version([sys.executable, "-m", "pytest", "--version"]),
            "fastapi": version([sys.executable, "-c", "import fastapi; print(fastapi.__version__)"]),
            "starlette": version([sys.executable, "-c", "import starlette; print(starlette.__version__)"]),
            "playwright": version([sys.executable, "-c", "import playwright; print(playwright.__version__)"]),
        },
        "file_count": len(files),
        "files": files,
        "tree_sha256": hashlib.sha256(
            "\n".join(f"{rel} {meta['sha256']}" for rel, meta in sorted(files.items())).encode()
        ).hexdigest(),
        "runs": [],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n")
    print(f"frozen {doc['file_count']} files -> {OUT}")
    print(f"tree_sha256 {doc['tree_sha256']}")


def verify():
    doc = json.loads(OUT.read_text())
    current = tree()
    frozen = doc["files"]
    added = sorted(set(current) - set(frozen))
    removed = sorted(set(frozen) - set(current))
    changed = sorted(rel for rel in set(current) & set(frozen) if current[rel]["sha256"] != frozen[rel]["sha256"])
    ok = not (added or removed or changed)
    print(json.dumps({
        "ok": ok,
        "frozen_files": len(frozen),
        "current_files": len(current),
        "added": added,
        "removed": removed,
        "changed": changed,
        "frozen_tree_sha256": doc["tree_sha256"],
    }, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if action == "write":
        write()
    elif action == "verify":
        sys.exit(verify())
    else:
        sys.exit(f"unknown action {action}")
