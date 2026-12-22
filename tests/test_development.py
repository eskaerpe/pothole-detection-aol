import json
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest

from app import p08_package as kit
from app import p08_run as runner
from scripts.build_development import build


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path/"input"
    rows = []
    for split, color in (("train", "red"), ("valid", "blue")):
        for sub in ("images", "labels"):
            (root/split/sub).mkdir(parents=True)
        image = f"{split}/images/{split}.jpg"
        label = f"{split}/labels/{split}.txt"
        Image.new("RGB", (20, 20), color).save(root/image)
        (root/label).write_text("0 .5 .5 .5 .5")
        rows.append(dict(id=split, source_id=split, image=image, label=label, split=split, original_split=split,
                         decision="approved_pothole_complete", annotation_policy="pothole-wet-dry-v1", rights_ref="fixture", review_ref="fixture",
                         hold=False, boxes=1, group=split, image_sha256=kit.sha(root/image),
                         label_sha256=kit.sha(root/label)))
    monkeypatch.setattr(kit, "hold_index", lambda _: (set(), set()))
    return root, {"purpose":"development", "class":"pothole", "annotation_policy":"pothole-wet-dry-v1", "records":rows}


def copy(source):
    root, data = source
    out = root.parent/"portable"
    kit.dump(root/"approved.json", data)
    return out, kit.materialize(root, kit.sha(root/"approved.json"), out, None)


def test_copy_and_score(source, monkeypatch):
    out, trusted = copy(source)
    monkeypatch.chdir(out.parent)
    records = kit.load_data(out, trusted)
    scored = runner.score(runner.images(out, records), lambda _: [(0.8,(5,5,15,15))], .5)
    assert scored["metrics"]["ap50"] == scored["metrics"]["recall"] == 1
    assert len(scored["frames"]) == 1
    (out/"valid/labels/valid.txt").write_text("")
    with pytest.raises(ValueError):
        kit.load_data(out, trusted)


@pytest.mark.parametrize("field,value", [
    ("hold",True), ("decision","UNKNOWN"), ("decision","approved_dry_complete"),
    ("annotation_policy","legacy-unspecified"), ("split","test"), ("original_split","test"),
    ("group","valid"), ("group","unknown-no-mp4-prefix"), ("image","../a.jpg"), ("label","train/labels/wrong.txt"),
    ("image_sha256","0"*64), ("rights_ref","")])
def test_reject(source, field, value):
    source[1]["records"][0][field] = value
    with pytest.raises(ValueError):
        copy(source)


def test_hold_collision(source, monkeypatch):
    monkeypatch.setattr(kit, "hold_index", lambda _: ({source[1]["records"][1]["image_sha256"]}, set()))
    with pytest.raises(ValueError, match="HOLD"):
        copy(source)


def test_reject_legacy_manifest_policy(source):
    source[1]["annotation_policy"] = "legacy-unspecified"
    with pytest.raises(ValueError, match="annotation policy"):
        copy(source)


def test_unsplit_dataset_two_is_train_only_with_origin(source):
    row = source[1]["records"][0]
    row.update(source_id="d2:fixture", original_split="unsplit", origin_ref="fixture-source")
    out, digest = copy(source)
    records = kit.load_data(out, digest, purpose="development")
    assert records[0]["original_split"] == "unsplit"


@pytest.mark.parametrize("change", [
    {"source_id": "d3:fixture", "original_split": "unsplit", "origin_ref": "fixture"},
    {"source_id": "d2:fixture", "original_split": "unsplit", "origin_ref": ""},
    {"source_id": "d2:fixture", "original_split": "train", "origin_ref": "fixture"},
])
def test_reject_unsupported_unsplit_origin(source, change):
    source[1]["records"][0].update(change)
    with pytest.raises(ValueError, match="original split"):
        copy(source)


def test_hold_alias(source, monkeypatch):
    monkeypatch.setattr(kit, "hold_index", lambda _: (set(), {"valid"}))
    source[1]["records"][1]["source_id"] = "d3:valid"
    with pytest.raises(ValueError, match="HOLD"):
        copy(source)


@pytest.mark.parametrize("line", ["1 .5 .5 .5 .5", "0 nan .5 .5 .5", "0 .9 .5 .5 .5"])
def test_labels(source, line):
    row = source[1]["records"][0]
    label = source[0]/row["label"]
    label.write_text(line)
    row["label_sha256"] = kit.sha(label)
    with pytest.raises(ValueError):
        copy(source)


def test_disk_failure(source, monkeypatch):
    original = kit.shutil.copyfile
    def fail(src, dest):
        if src.suffix == ".txt":
            raise OSError("full")
        return original(src, dest)
    monkeypatch.setattr(kit.shutil, "copyfile", fail)
    with pytest.raises(OSError):
        copy(source)
    assert not (source[0].parent/"portable").exists()
    assert not list(source[0].parent.rglob("release.json"))


def test_video(tmp_path):
    for length in [5, 61]:
        path = tmp_path/f"{length}.mp4"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                        f"color=size=32x32:rate=1:duration={length}", "-c:v","libx264",
                        "-threads","1",str(path)], check=True, timeout=20)
        if length == 61:
            with pytest.raises(ValueError, match="limits"):
                runner.video_samples(path)
        else:
            samples = runner.video_samples(path)
            assert [x[1] for x in samples] == [0,2,4]
            assert runner.score(samples, lambda _: [], .5)["metrics"] is None


def test_no_approval_or_fake_weights(tmp_path):
    with pytest.raises(ValueError):
        runner.run({"mode":"train"}, tmp_path)
    fake = tmp_path/"fake.onnx"
    fake.write_bytes(b"fixture")
    with pytest.raises(ValueError, match="identity"):
        runner.run(dict(mode="baseline", approved="baseline", model=fake, authorization_ref="x",
                        class_ref="x", license_ref="x", operator="x"), tmp_path)


def test_preflight(tmp_path):
    root = tmp_path/"kit"
    digest = build(root)
    notebook = json.loads((root/"notebooks/development.ipynb").read_text())
    script = "\n".join("".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code")
    def execute():
        return subprocess.run([sys.executable,"-I","-B","-c",script], cwd=tmp_path,
                              input=f"{root}\n{digest}\n\n", text=True, capture_output=True)
    assert execute().returncode == 0
    (root/"app/extra.py").touch()
    assert execute().returncode != 0
