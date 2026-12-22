"""Prepare quarantined label candidates from an inspected review report."""

import argparse
import json
from pathlib import Path
import shutil

from PIL import Image

from app.p08_package import check, dump, sha
from app.pilot_protocol_adapter import _box


def prepare(root, queue_path, report_path, output, queue_sha, report_sha):
    root = root.resolve(strict=True)
    check(sha(queue_path) == queue_sha and sha(report_path) == report_sha, "input digest")
    queue = json.loads(queue_path.read_bytes())
    source = {r["source_id"]: r for r in queue}
    check(len(source) == len(queue), "duplicate queue id")
    report = json.loads(report_path.read_bytes())
    check(report["purpose"] == "review triage only; no dataset or rights approval", "report purpose")
    check(isinstance(report["annotator"], str) and report["annotator"].strip(), "annotator")
    output = output.resolve()
    check(not output.exists() and not output.is_relative_to(root), "output")
    output.mkdir(mode=0o700)
    (output / "images").mkdir(mode=0o700)
    (output / "labels").mkdir(mode=0o700)
    rows, seen = [], set()
    for item in report["items"]:
        key = item["source_id"]
        check(key in source and key not in seen, "source id")
        seen.add(key)
        src = source[key]
        eligible_reason = (src["reason"] == "UNKNOWN_D3_dry_review_held" or
                           (key.startswith("d2:") and
                            src["reason"] == "UNKNOWN_D2_dry_review_rights_group"))
        check(eligible_reason and src["split"] == item["split"] and
              src["image_sha256"] == item["image_sha256"] and
              src["label_sha256"] == item["original_label_sha256"], "source identity")
        check(type(item["number"]) is int and 0 < item["number"] < 100000, "number")
        status = item["status"]
        check(status in ("positive", "negative", "unassessable"), "status")
        image = (root / src["image"]).resolve(strict=True)
        original = (root / src["label"]).resolve(strict=True)
        check(image.is_relative_to(root) and original.is_relative_to(root) and
              sha(image) == src["image_sha256"] and sha(original) == src["label_sha256"], "source hash")
        with Image.open(image) as im:
            check(im.format == "JPEG" and im.getexif().get(274, 1) == 1, "image format")
            width, height = im.size
        boxes = [_box(b, width, height) for b in item["reviewed_boxes"]]
        check(bool(boxes) == (status == "positive"), "boxes")
        if status == "unassessable":
            check(item["reason"].strip(), "exclusion reason")
            rows.append(dict(source_id=key, status=status, reason=item["reason"]))
            continue
        stem = str(item["number"])
        target_image, target_label = output / "images" / (stem + ".jpg"), output / "labels" / (stem + ".txt")
        with image.open("rb") as inp, target_image.open("xb") as out:
            shutil.copyfileobj(inp, out)
        check(sha(target_image) == src["image_sha256"], "copy hash")
        with target_label.open("x", encoding="utf-8") as out:
            for x1, y1, x2, y2 in boxes:
                values = ((x1+x2)/2/width, (y1+y2)/2/height, (x2-x1)/width, (y2-y1)/height)
                out.write("0 " + " ".join(format(v, ".12f") for v in values) + "\n")
        rows.append(dict(source_id=key, status=status, split=src["split"], group=src["component"],
                         image="images/" + stem + ".jpg", label="labels/" + stem + ".txt",
                         image_sha256=sha(target_image), label_sha256=sha(target_label),
                         original_label_sha256=src["label_sha256"],
                         prefill_review_sha256=item.get("prefill_review_sha256"), boxes=len(boxes)))
    check(rows, "empty report")
    manifest = dict(purpose="quarantined review candidates; not approved for training",
                    annotator=report["annotator"], queue_sha256=queue_sha, report_sha256=report_sha,
                    annotation_policy=report.get("annotation_policy", "legacy-unspecified"),
                    rights="unverified", records=rows)
    dump(output / "manifest.json", manifest)
    return sha(output / "manifest.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "queue", "report", "output", "queue_sha", "report_sha"):
        parser.add_argument(key)
    a = parser.parse_args()
    print(prepare(Path(a.root), Path(a.queue), Path(a.report), Path(a.output), a.queue_sha, a.report_sha))
