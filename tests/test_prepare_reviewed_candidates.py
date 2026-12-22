import json

import pytest
from PIL import Image

from app.p08_package import sha, targets
from scripts.prepare_reviewed_candidates import prepare


def fixture_inputs(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    Image.new("RGB", (100, 80)).save(root / "image.jpg")
    (root / "old.txt").write_text("0 .2 .25 .2 .25\n")
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps([dict(source_id="source", split="train", component="g1",
        reason="UNKNOWN_D3_dry_review_held", image="image.jpg", label="old.txt",
        image_sha256=sha(root / "image.jpg"), label_sha256=sha(root / "old.txt"))]))
    report = tmp_path / "review.json"
    report.write_text(json.dumps(dict(purpose="review triage only; no dataset or rights approval",
        annotator="fixture", items=[dict(source_id="source", number=1, split="train",
        image_sha256=sha(root / "image.jpg"), original_label_sha256=sha(root / "old.txt"),
        status="positive", reviewed_boxes=[[10, 10, 30, 30]], reason="", prefill_review_sha256="prior-review")])))
    return root, queue, report


def test_prepares_quarantined_corrected_copy(tmp_path):
    root, queue, report = fixture_inputs(tmp_path)
    out = tmp_path / "candidate"
    digest = prepare(root, queue, report, out, sha(queue), sha(report))
    manifest = json.loads((out / "manifest.json").read_text())
    assert digest == sha(out / "manifest.json")
    assert manifest["rights"] == "unverified"
    assert manifest["records"][0]["prefill_review_sha256"] == "prior-review"
    assert "not approved for training" in manifest["purpose"]
    assert targets(out / "labels/1.txt")[0] == pytest.approx((.1, .125, .3, .375))
    assert sha(out / "images/1.jpg") == sha(root / "image.jpg")
    assert (root / "old.txt").read_text() == "0 .2 .25 .2 .25\n"
    with pytest.raises(ValueError, match="output"):
        prepare(root, queue, report, out, sha(queue), sha(report))


def test_rejects_source_changes_and_untrusted_report(tmp_path):
    root, queue, report = fixture_inputs(tmp_path)
    with pytest.raises(ValueError, match="input digest"):
        prepare(root, queue, report, tmp_path / "out1", sha(queue), "0" * 64)
    (root / "old.txt").write_text("changed")
    with pytest.raises(ValueError, match="source hash"):
        prepare(root, queue, report, tmp_path / "out2", sha(queue), sha(report))
    assert not (tmp_path / "out2/manifest.json").exists()


def test_dataset_two_candidate_remains_quarantined_and_hold_is_rejected(tmp_path):
    root, queue, report = fixture_inputs(tmp_path)
    data = json.loads(queue.read_text())
    data[0].update(source_id="d2:example", reason="UNKNOWN_D2_dry_review_rights_group", component=None)
    queue.write_text(json.dumps(data))
    review = json.loads(report.read_text())
    review["items"][0]["source_id"] = "d2:example"
    report.write_text(json.dumps(review))
    out = tmp_path / "candidate"
    prepare(root, queue, report, out, sha(queue), sha(report))
    result = json.loads((out / "manifest.json").read_text())
    assert result["rights"] == "unverified" and result["records"][0]["group"] is None
    data[0]["reason"] = "HOLD"
    queue.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="source identity"):
        prepare(root, queue, report, tmp_path / "held", sha(queue), sha(report))
