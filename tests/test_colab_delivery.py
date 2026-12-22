import json
from pathlib import Path
import subprocess
import sys
import types
import zipfile

import pytest

from app import p08_package as kit
from scripts.colab_bundle import bundle, notebook, unpack
from scripts.colab_data import approved
from test_development import source


def test_valid_only_and_notebook(source, tmp_path):
    root, data = source
    valid = data["records"][1]
    manifest = approved([valid], [valid], "validation")
    external = tmp_path/"decision.json"
    kit.dump(external, manifest)
    dest = tmp_path/"release"
    digest = kit.materialize(root, kit.sha(external), dest, None, approval=external)
    assert not (dest/"train").exists()
    out = tmp_path/"handover"
    bundle(out)
    archive = out/"dataset.zip"
    with zipfile.ZipFile(archive,"x") as z:
        for p in dest.rglob("*"):
            if p.is_file():
                z.write(p,p.relative_to(dest).as_posix())
    notebook = json.loads((out/"Pothole.ipynb").read_text())
    code = "\n".join("".join(c["source"]) for c in notebook["cells"] if c["cell_type"]=="code")
    code = code.replace("Path('/content')","Path.cwd()").replace("archive_sha = ''",f"archive_sha = '{kit.sha(archive)}'")
    code = code.replace("data_sha = ''",f"data_sha = '{digest}'")
    code = code.replace("mode = ''","mode = 'baseline'")
    result = subprocess.run([sys.executable,"-I","-B","-c",code], cwd=out, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert "'train': 0, 'valid': 1" in result.stdout
    assert not list(out.glob("output-*"))


def test_bundle_contains_importable_video_development_scorer(tmp_path):
    out = tmp_path / "handover"
    bundle(out)
    extracted = tmp_path / "code"
    unpack(out / "kit.zip", kit.sha(out / "kit.zip"), extracted)
    command = ("import sys; sys.path.insert(0, sys.argv[1]); "
               "from scripts.score_video_development import score; "
               "print(callable(score))")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", command, str(extracted)],
                            cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_notebook_reports_missing_dependency_before_importing_kit(tmp_path):
    out = tmp_path / "handover"
    bundle(out)
    cell = "".join(notebook(kit.sha(out / "kit.zip"), "1" * 64)["cells"][1]["source"])
    shim = """from pathlib import Path
original_version = importlib.metadata.version
def missing_version(name):
    if name == 'numpy':
        raise importlib.metadata.PackageNotFoundError(name)
    return original_version(name)
importlib.metadata.version = missing_version
"""
    cell = cell.replace("from pathlib import Path\n", shim, 1)
    cell = cell.replace("Path('/content')", "Path.cwd()")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", cell], cwd=out,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "numpy belum tersedia" in result.stdout
    assert "Dependensi CPU belum tersedia: numpy" in result.stderr
    assert "Inventaris kode berubah" not in result.stderr


def test_notebook_reports_training_checkpoint(tmp_path, capsys):
    cell = "".join(notebook("0" * 64, "1" * 64)["cells"][-1]["source"])
    cell = cell.replace("approved=''", "approved='train'")

    def fixture_run(config, output):
        assert config["mode"] == "train"
        checkpoint = output / "tune/weights/best.pt"
        checkpoint.parent.mkdir(parents=True)
        checkpoint.write_bytes(b"fixture checkpoint")
        return "fixture-run-digest"

    namespace = dict(mode="train", base=tmp_path, data=tmp_path / "data", data_sha="fixture",
                     release="fixture", run=fixture_run, sha=kit.sha, json=json)
    exec(compile(cell, "fixture-notebook", "exec"), namespace)
    output = capsys.readouterr().out
    assert "fixture-run-digest" in output
    assert "tune/weights/best.pt" in output
    assert kit.sha(tmp_path / "output-train/tune/weights/best.pt") in output


def test_decision_mismatch(source):
    rows = source[1]["records"]
    for change in ({"hold":True}, {"label_sha256":"wrong"}, {"source_id":"missing"},
                   {"decision":"approved_dry_complete"}, {"annotation_policy":"legacy-unspecified"}):
        with pytest.raises(ValueError):
            approved(rows,[dict(rows[1],**change)],"validation")
    with pytest.raises(ValueError):
        approved(rows, rows, "validation")


def test_unsplit_dataset_two_source_is_recorded_honestly(source):
    row = dict(source[1]["records"][0], source_id="d2:fixture", original_split=None)
    decision = dict(row, original_split="unsplit", origin_ref="fixture-source")
    result = approved([row], [decision], "development")
    assert result["records"][0]["original_split"] == "unsplit"
    decision["original_split"] = "train"
    with pytest.raises(ValueError, match="origin evidence"):
        approved([row], [decision], "development")


def test_zip_traversal(tmp_path):
    archive = tmp_path/"bad.zip"
    with zipfile.ZipFile(archive,"x") as z:
        z.writestr("../escaped","bad")
    with pytest.raises(ValueError):
        unpack(archive,kit.sha(archive),tmp_path/"out")
    assert not (tmp_path/"escaped").exists()


def test_export_does_not_access_dataset(tmp_path, monkeypatch):
    from app import p08_run
    monkeypatch.setattr(p08_run, "load_data", lambda *a, **kw: pytest.fail("opened data"))
    model = tmp_path/"tuned.pt"
    model.write_bytes(b"fixture")
    cfg = dict(mode="export", approved="export", model=model.as_posix(), authorization_ref="fixture",
               license_ref="fixture", class_ref="fixture", operator="fixture", training_record_ref="fixture",
               trained_sha256=kit.sha(model), trained_bytes=7, baseline_gap_ref="", colab_approval_ref="")
    with pytest.raises(ValueError, match="training gate"):
        p08_run.run(cfg, tmp_path/"out")


def test_training_wiring_with_fixture_detector(source, tmp_path, monkeypatch):
    from app import p08_run

    root, data = source
    kit.dump(root / "approved.json", data)
    release = tmp_path / "release"
    digest = kit.materialize(root, kit.sha(root / "approved.json"), release, None)
    weights = tmp_path / "fixture.pt"
    weights.write_bytes(b"fixture weights, never executed")
    original_loads = json.loads

    def fixture_loads(value, *args, **kwargs):
        parsed = original_loads(value, *args, **kwargs)
        if isinstance(parsed, dict) and parsed.get("repository") == "peterhdd/pothole-detection-yolov8":
            parsed["files"] = [{"path": "fixture.pt", "sha256": kit.sha(weights),
                                "bytes": weights.stat().st_size}]
        return parsed

    monkeypatch.setattr(json, "loads", fixture_loads)
    calls = []

    class FixtureYOLO:
        def __init__(self, path):
            assert Path(path).read_bytes() == weights.read_bytes()

        def train(self, **kwargs):
            calls.append(kwargs)
            config = json.loads(Path(kwargs["data"]).read_bytes())
            assert (Path(config["path"]) / config["train"] / "train.jpg").is_file()
            assert (Path(config["path"]) / config["val"] / "valid.jpg").is_file()
            checkpoint = Path(kwargs["project"]) / kwargs["name"] / "weights" / "best.pt"
            checkpoint.parent.mkdir(parents=True)
            checkpoint.write_bytes(b"fixture checkpoint")

    google = types.ModuleType("google")
    colab = types.ModuleType("google.colab")
    google.colab = colab
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.colab", colab)
    monkeypatch.setitem(sys.modules, "ultralytics", types.SimpleNamespace(__version__="8.4.7", YOLO=FixtureYOLO))
    cfg = dict(mode="train", approved="train", model=str(weights), input=str(release),
               input_sha256=digest, authorization_ref="fixture", operator="fixture",
               license_ref="fixture", class_ref="fixture", baseline_gap_ref="fixture",
               colab_approval_ref="fixture")
    output = tmp_path / "output"
    result = p08_run.run(cfg, output)
    assert result == kit.sha(output / "complete.json")
    assert len(calls) == 1 and calls[0]["epochs"] == 5 and calls[0]["device"] == 0
    assert json.loads((output / "complete.json").read_bytes())["tune/weights/best.pt"] == kit.sha(
        output / "tune/weights/best.pt")


def test_reject_training_bundle_before_reading_pairs(source, tmp_path, monkeypatch):
    root, data = source
    kit.dump(root/"approved.json", data)
    dest = tmp_path/"release"
    digest = kit.materialize(root, kit.sha(root/"approved.json"), dest, None)
    monkeypatch.setattr(kit, "validate", lambda *a: pytest.fail("opened pairs"))
    with pytest.raises(ValueError, match="purpose"):
        kit.load_data(dest, digest, purpose="validation")


def test_video_review_requires_complete_trace(tmp_path, monkeypatch):
    from scripts import pilot_review
    import numpy as np
    pixels = np.zeros((8,8,3), dtype=np.uint8)
    samples = [(str(i),i,pixels,None) for i in range(3)]
    monkeypatch.setattr(pilot_review, "video_samples", lambda _: samples)
    run = tmp_path/"run"
    run.mkdir()
    video = tmp_path/"video"
    video.write_bytes(b"fixture")
    kit.dump(run/"config.json", dict(input="/content/clip.mp4", input_sha256=kit.sha(video),
                                     match_iou=.5, mode="video"))
    kit.dump(run/"results.json", dict(frames=[
        dict(id=str(i),seconds=i,predictions=[[.9,[0,0,3,3]]]) for i in range(3)]))
    kit.dump(run/"complete.json",kit.inventory(run))
    digest = kit.sha(run/"complete.json")
    folder = tmp_path/"blind"
    pilot_review.prepare(run,folder,digest,video)
    data = json.loads((folder/"labels.json").read_bytes())
    data.update(annotator="fixture A", reviewer="fixture B")
    with pytest.raises(ValueError, match="incomplete"):
        pilot_review.evaluate(run,folder,data,digest,video)
    a,b,c = data["frames"]
    a.update(status="positive",boxes=[[0,0,3,3]])
    b.update(status="negative")
    c.update(status="unassessable",reason="blur")
    result = pilot_review.evaluate(run,folder,data,digest,video)
    assert result["metrics"]["precision"] == .5 and result["excluded"] == {"blur":1}
    from scripts.compare_reviews import compare
    from copy import deepcopy
    template = json.loads((folder/"labels.json").read_bytes())
    with pytest.raises(ValueError, match="two separate"):
        compare(template, data, data)
    second = deepcopy(data)
    second["annotator"] = "fixture B"
    assert not compare(template,data,second)["conflicts"]
    second["frames"][0]["boxes"][0][2] = 5
    assert compare(template,data,second)["conflicts"][0]["differences"] == ["boxes"]
    data["frames"][0]["boxes"].append([1,1,5,5])
    second["frames"][0]["boxes"] = data["frames"][0]["boxes"][::-1]
    assert compare(template,data,second)["conflicts"][0]["differences"] == ["boxes"]
    second["frames"][0]["id"] = "other"
    with pytest.raises(ValueError, match="mismatch"):
        compare(template,data,second)
    pixels[0,0,0] = 255
    with pytest.raises(ValueError, match="decoded frame"):
        pilot_review.evaluate(run,folder,data,digest,video)
