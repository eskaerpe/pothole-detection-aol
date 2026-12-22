import json
from pathlib import Path
import shutil
import zipfile

import pytest

from app import p08_package as kit
from scripts import package_reviewed_candidates as packaging
from test_development import source


def inputs(source, tmp_path):
    root, data = source
    candidates = tmp_path / "candidate"
    (candidates / "images").mkdir(parents=True)
    (candidates / "labels").mkdir()
    queue, records, decisions = [], [], []
    for index, item in enumerate(data["records"], 1):
        image, label = candidates / "images" / f"{index}.jpg", candidates / "labels" / f"{index}.txt"
        image.write_bytes((root / item["image"]).read_bytes())
        label.write_text("0 .5 .5 .4 .4\n")
        queue.append(dict(source_id=item["source_id"], split=item["split"], original_split=item["split"],
                          reason="UNKNOWN_D3_dry_review_held", image_sha256=kit.sha(image),
                          label_sha256=item["label_sha256"]))
        records.append(dict(source_id=item["source_id"], split=item["split"], status="positive",
                            image=f"images/{index}.jpg", label=f"labels/{index}.txt", boxes=1,
                            prefill_review_sha256="prior-review",
                            image_sha256=kit.sha(image), label_sha256=kit.sha(label),
                            original_label_sha256=item["label_sha256"]))
    queue_path = tmp_path / "queue.json"
    kit.dump(queue_path, queue)
    kit.dump(candidates / "manifest.json", dict(purpose="quarantined review candidates; not approved for training",
             annotation_policy=kit.TARGET_POLICY, queue_sha256=kit.sha(queue_path),
             report_sha256="fixture-report", records=records))
    for row in records:
        decisions.append(dict(source_id=row["source_id"], candidate_manifest_sha256=kit.sha(candidates / "manifest.json"),
                              image_sha256=row["image_sha256"], label_sha256=row["label_sha256"],
                              decision="approved_pothole_complete", annotation_policy=kit.TARGET_POLICY,
                              hold=False, rights_ref="fixture", review_ref="fixture", group=row["split"],
                              original_split=row["split"]))
    decision_path = tmp_path / "decisions.json"
    kit.dump(decision_path, decisions)
    return candidates, queue_path, decision_path


def run_package(paths, output):
    candidates, queue, decisions = paths
    return packaging.package([(candidates, kit.sha(candidates / "manifest.json"))], queue, decisions,
                             Path("unused"), output, kit.sha(queue), kit.sha(decisions))


def test_corrected_labels_are_packaged_with_provenance(source, tmp_path, monkeypatch):
    monkeypatch.setattr(packaging, "hold_index", lambda _: (set(), set()))
    paths = inputs(source, tmp_path)
    archive_sha, release_sha = run_package(paths, tmp_path / "out")
    out = tmp_path / "out"
    assert archive_sha == kit.sha(out / "dataset.zip")
    rows = kit.load_data(out / "data", release_sha, purpose="development")
    assert len(rows) == 2
    assert all(kit.targets(out / "data" / r["label"])[0] == pytest.approx((.3, .3, .7, .7)) for r in rows)
    assert all(r["original_label_sha256"] != r["label_sha256"] for r in rows)
    assert all(r["review_report_sha256"] == "fixture-report" for r in rows)
    assert all(r["prefill_review_sha256"] == "prior-review" for r in rows)
    with zipfile.ZipFile(out / "dataset.zip") as z:
        assert z.testzip() is None and "release.json" in z.namelist()


def test_rejects_hold_and_dry_only_decisions(source, tmp_path, monkeypatch):
    paths = inputs(source, tmp_path)
    candidates, queue, decisions = paths
    data = json.loads(decisions.read_text())
    monkeypatch.setattr(packaging, "hold_index", lambda _: ({data[0]["image_sha256"]}, set()))
    with pytest.raises(ValueError, match="HOLD"):
        run_package(paths, tmp_path / "held")
    monkeypatch.setattr(packaging, "hold_index", lambda _: (set(), set()))
    data[0]["decision"] = "approved_dry_complete"
    decisions.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="approval"):
        run_package(paths, tmp_path / "legacy")
    assert not (tmp_path / "held").exists() and not (tmp_path / "legacy").exists()


def test_multiple_review_batches_can_form_one_package(source, tmp_path, monkeypatch):
    monkeypatch.setattr(packaging, "hold_index", lambda _: (set(), set()))
    candidates, queue, decisions = inputs(source, tmp_path)
    base = json.loads((candidates / "manifest.json").read_text())
    selected = json.loads(decisions.read_text())
    batches = []
    for index, row in enumerate(base["records"]):
        folder = tmp_path / f"batch-{index}"
        shutil.copytree(candidates, folder)
        manifest = dict(base, records=[row], report_sha256=f"report-{index}")
        (folder / "manifest.json").write_text(json.dumps(manifest))
        digest = kit.sha(folder / "manifest.json")
        selected[index]["candidate_manifest_sha256"] = digest
        batches.append((folder, digest))
    decisions.write_text(json.dumps(selected))
    archive, release = packaging.package(batches, queue, decisions, Path("unused"), tmp_path / "out",
                                         kit.sha(queue), kit.sha(decisions))
    rows = kit.load_data(tmp_path / "out/data", release, purpose="development")
    assert {r["review_report_sha256"] for r in rows} == {"report-0", "report-1"}
    assert archive == kit.sha(tmp_path / "out/dataset.zip")


def test_rejects_group_shared_between_train_and_valid(source, tmp_path, monkeypatch):
    monkeypatch.setattr(packaging, "hold_index", lambda _: (set(), set()))
    paths = inputs(source, tmp_path)
    decisions = json.loads(paths[2].read_text())
    decisions[1]["group"] = decisions[0]["group"]
    paths[2].write_text(json.dumps(decisions))
    with pytest.raises(ValueError, match="group"):
        run_package(paths, tmp_path / "out")
    assert not (tmp_path / "out/dataset.zip").exists()


def test_packages_unsplit_dataset_two_without_fabricating_split(source, tmp_path, monkeypatch):
    monkeypatch.setattr(packaging, "hold_index", lambda _: (set(), set()))
    candidates, queue_path, decisions_path = inputs(source, tmp_path)
    queue = json.loads(queue_path.read_text())
    queue[0].update(source_id="d2:fixture", original_split=None,
                    reason="UNKNOWN_D2_dry_review_rights_group")
    queue_path.write_text(json.dumps(queue))
    manifest_path = candidates / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["queue_sha256"] = kit.sha(queue_path)
    manifest["records"][0]["source_id"] = "d2:fixture"
    manifest_path.write_text(json.dumps(manifest))
    decisions = json.loads(decisions_path.read_text())
    for d in decisions:
        d["candidate_manifest_sha256"] = kit.sha(manifest_path)
    decisions[0].update(source_id="d2:fixture", original_split="unsplit", origin_ref="fixture-source")
    decisions_path.write_text(json.dumps(decisions))
    _, release = run_package((candidates, queue_path, decisions_path), tmp_path / "out")
    rows = kit.load_data(tmp_path / "out/data", release, purpose="development")
    d2 = next(r for r in rows if r["source_id"] == "d2:fixture")
    assert d2["original_split"] == "unsplit" and d2["origin_ref"] == "fixture-source"
    decisions[0]["original_split"] = "train"
    decisions_path.write_text(json.dumps(decisions))
    with pytest.raises(ValueError, match="origin evidence"):
        run_package((candidates, queue_path, decisions_path), tmp_path / "wrong")
