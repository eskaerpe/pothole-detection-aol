import json
from pathlib import Path
import shutil
import subprocess
import sys

from app.p08_package import check, dump, inventory, sha


ROOT = Path(__file__).resolve().parents[1]
FILES = ["notebooks/development.ipynb", "models/pothole-baseline.json",
         "docs/teknis/development-kit.md", "app/__init__.py", "app/p08_package.py",
         "app/p08_run.py", "app/pilot_metrics.py", "app/pilot_onnx.py",
         "app/pilot_protocol_adapter.py", "app/colab_readiness.py",
         "app/pilot_split_audit.py", "scripts/score_video_development.py"]


def build(out):
    check(not out.is_relative_to(ROOT), "use an isolated directory")
    out.mkdir(mode=0o700)
    for name in FILES:
        source = ROOT / name
        target = out / ("README.md" if name.startswith("docs/") else name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        check(sha(source) == sha(target), "copy")
    notebook = json.loads((out/FILES[0]).read_bytes())
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            compile("".join(cell["source"]), "development.ipynb", "exec")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    (out/"requirements-cpu.txt").write_text("numpy==2.4.6\npillow==13.0.0\nonnxruntime==1.32.0\n")
    dump(out/"release.json", dict(scope="code-only", base_revision=revision, files=inventory(out)))
    return sha(out/"release.json")


if __name__ == "__main__":
    print(build(Path(sys.argv[1]).resolve()))
