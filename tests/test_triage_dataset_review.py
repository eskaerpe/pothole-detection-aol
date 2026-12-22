import json

import pytest
from PIL import Image

from app.p08_package import sha
from scripts.triage_dataset_review import triage


def setup_review(tmp_path):
    folder = tmp_path / "gambar"
    folder.mkdir()
    image = folder / "1.png"
    Image.new("RGB", (100, 80)).save(image)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([dict(number=1, source_id="source", split="valid", boxes=1,
                                         image_sha256="source-image", label_sha256="source-label")]))
    digest = sha(manifest)
    frame = dict(id="1", seconds=0, width=100, height=80, sha256=sha(image), status="pending",
                 boxes=[[10, 10, 30, 30]], reason="", context=[])
    template = dict(run_sha256=digest, video_sha256=digest, frames=[frame], annotator="", reviewer="")
    (folder / "labels.json").write_text(json.dumps(template))
    frame.update(status="positive", boxes=[[10, 10, 35, 30]])
    template["annotator"] = "reviewer"
    review = tmp_path / "review.json"
    review.write_text(json.dumps(template))
    return folder, manifest, review, sha(folder / "labels.json"), digest


def test_preserves_human_edit_without_approving_it(tmp_path):
    folder, manifest, review, template_sha, digest = setup_review(tmp_path)
    result = triage(folder, manifest, review, template_sha, digest)
    assert result["counts"] == {"positive": 1}
    assert result["items"][0]["changed"] is True
    assert result["items"][0]["reviewed_boxes"] == [[10, 10, 35, 30]]
    assert "no dataset or rights approval" in result["purpose"]


def test_rejects_incomplete_and_modified_sources(tmp_path):
    folder, manifest, review, template_sha, digest = setup_review(tmp_path)
    data = json.loads(review.read_text())
    data["frames"][0]["status"] = "pending"
    review.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unfinished review"):
        triage(folder, manifest, review, template_sha, digest)
    data["frames"][0]["status"] = "positive"
    review.write_text(json.dumps(data))
    (folder / "1.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="image digest"):
        triage(folder, manifest, review, template_sha, digest)


def test_rejects_review_from_different_annotation_policy(tmp_path):
    folder, manifest, review, _, digest = setup_review(tmp_path)
    template_path = folder / "labels.json"
    template = json.loads(template_path.read_text())
    template["annotation_policy"] = "pothole-wet-dry-v1"
    template_path.write_text(json.dumps(template))
    with pytest.raises(ValueError, match="annotation policy"):
        triage(folder, manifest, review, sha(template_path), digest)
    updated = json.loads(review.read_text())
    updated["annotation_policy"] = "pothole-wet-dry-v1"
    review.write_text(json.dumps(updated))
    result = triage(folder, manifest, review, sha(template_path), digest)
    assert result["counts"] == {"positive": 1}
    assert result["annotation_policy"] == "pothole-wet-dry-v1"
