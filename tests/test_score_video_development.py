import json

import pytest
from PIL import Image

from app.p08_package import sha
from scripts.score_video_development import score


def make_fixture(tmp_path):
    package, run = tmp_path / "data", tmp_path / "run"
    images = package / "nelson" / "images"
    labels = package / "nelson" / "labels"
    images.mkdir(parents=True)
    labels.mkdir()
    run.mkdir()
    image, label = images / "7.png", labels / "7.txt"
    Image.new("RGB", (100, 100)).save(image)
    label.write_text("0 0.2 0.2 0.2 0.2\n")
    manifest = {"purpose": "development-video-evaluation-only",
                "clips": {"nelson": {"video_sha256": "video"}},
                "frames": [{"clip": "nelson", "id": "7", "seconds": 2.0,
                            "image_sha256": sha(image), "label_sha256": sha(label),
                            "boxes_xyxy": [[10, 10, 30, 30]], "status": "positive",
                            "coordinates_review_pending": True}]}
    (package / "manifest.json").write_text(json.dumps(manifest))
    (run / "config.json").write_text(json.dumps({"input_sha256": "video", "match_iou": .5}))
    (run / "results.json").write_text(json.dumps({"frames": [{"id": "7", "seconds": 2.0,
                                           "predictions": [[.9, [10, 10, 30, 30]]]}]}))
    (run / "complete.json").write_text(json.dumps({n: sha(run / n) for n in ("config.json", "results.json")}))
    return package, run, sha(package / "manifest.json"), sha(run / "complete.json")


def test_matching_frame_and_pending_review_are_reported(tmp_path):
    package, run, manifest, digest = make_fixture(tmp_path)
    result = score(package, run, "nelson", manifest, digest)
    assert result["metrics"]["tp"] == 1
    assert result["trace"][0]["coordinates_review_pending"] is True


def test_rejects_changed_labels_and_changed_run(tmp_path):
    package, run, manifest, digest = make_fixture(tmp_path)
    (package / "nelson/labels/7.txt").write_text("")
    with pytest.raises(ValueError, match="frame digest"):
        score(package, run, "nelson", manifest, digest)
    (package / "nelson/labels/7.txt").write_text("0 0.2 0.2 0.2 0.2\n")
    (run / "results.json").write_text("{}")
    with pytest.raises(ValueError, match="run file digest"):
        score(package, run, "nelson", manifest, digest)
