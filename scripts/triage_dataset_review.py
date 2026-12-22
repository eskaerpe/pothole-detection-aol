"""Inspect a human review export without changing source data or approvals."""

import argparse
from collections import Counter
import json
from pathlib import Path

from PIL import Image

from app.p08_package import check, dump, sha
from app.pilot_protocol_adapter import _box


def triage(folder, source_manifest, review, template_sha, manifest_sha):
    template_path = folder / "labels.json"
    check(sha(template_path) == template_sha, "template digest")
    check(sha(source_manifest) == manifest_sha, "source manifest digest")
    template = json.loads(template_path.read_bytes())
    sources = json.loads(source_manifest.read_bytes())
    labels = json.loads(review.read_bytes())
    if template.get("annotation_policy"):
        check(labels.get("annotation_policy") == template["annotation_policy"], "annotation policy")
    policy = template.get("annotation_policy") or labels.get("annotation_policy") or "legacy-unspecified"
    check(policy in ("pothole-wet-dry-v1", "legacy-unspecified"), "annotation policy")
    check(template["run_sha256"] == template["video_sha256"] == manifest_sha, "source binding")
    check(all(labels[k] == template[k] for k in ("run_sha256", "video_sha256")), "review binding")
    check(isinstance(labels["annotator"], str) and labels["annotator"].strip(), "annotator")
    check(len(sources) == len(template["frames"]) == len(labels["frames"]) > 0, "count")
    results, seen = [], set()
    for src, before, after in zip(sources, template["frames"], labels["frames"], strict=True):
        key = before["id"]
        check(isinstance(key, str) and key.isdigit() and key == str(src["number"]) and key not in seen,
              "source identity")
        seen.add(key)
        check(all(after[k] == before[k] for k in ("id", "seconds", "width", "height", "sha256")),
              "frame identity")
        image = folder / (key + ".png")
        check(sha(image) == before["sha256"], "image digest")
        with Image.open(image) as im:
            check(im.size == (before["width"], before["height"]), "image dimensions")
        old = [_box(box, before["width"], before["height"]) for box in before["boxes"]]
        new = [_box(box, before["width"], before["height"]) for box in after["boxes"]]
        check(len(old) == src["boxes"], "old box count")
        status = after["status"]
        check(status in ("positive", "negative", "unassessable") and
              bool(new) == (status == "positive"), "unfinished review")
        check(isinstance(after["reason"], str) and
              (status != "unassessable" or after["reason"].strip()), "exclusion reason")
        check(isinstance(after["context"], list) and all(isinstance(x, str) for x in after["context"]), "context")
        results.append(dict(number=src["number"], source_id=src["source_id"], split=src["split"],
                            image_sha256=src["image_sha256"], original_label_sha256=src["label_sha256"],
                            prefill_review_sha256=src.get("prefill_review_sha256"),
                            status=status, original_boxes=old, reviewed_boxes=new,
                            changed=old != new, reason=after["reason"], context=after["context"]))
    return dict(purpose="review triage only; no dataset or rights approval", annotator=labels["annotator"],
                annotation_policy=policy,
                template_sha256=template_sha, source_manifest_sha256=manifest_sha,
                review_sha256=sha(review), counts=dict(Counter(r["status"] for r in results)), items=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("folder", "source_manifest", "review", "template_sha", "manifest_sha", "output"):
        parser.add_argument(key)
    args = parser.parse_args()
    result = triage(Path(args.folder), Path(args.source_manifest), Path(args.review),
                    args.template_sha, args.manifest_sha)
    dump(Path(args.output), result)
    print(json.dumps(result["counts"]))
