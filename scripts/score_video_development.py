"""Compare saved video predictions with the development frame package."""

import argparse
import json
from pathlib import Path

from app.p08_package import check, dump, sha, targets
from app.pilot_metrics import evaluate_frame, summarize


def score(package, run, clip, manifest_sha, run_sha):
    check(clip in ("nelson", "wildan"), "clip")
    check(sha(package / "manifest.json") == manifest_sha, "manifest digest")
    manifest = json.loads((package / "manifest.json").read_bytes())
    check(manifest["purpose"] == "development-video-evaluation-only", "scope")
    check(sha(run / "complete.json") == run_sha, "run digest")
    hashes = json.loads((run / "complete.json").read_bytes())
    for name in ("config.json", "results.json"):
        check(sha(run / name) == hashes[name], "run file digest")
    cfg = json.loads((run / "config.json").read_bytes())
    metadata = manifest["clips"][clip]
    check(cfg["input_sha256"] == metadata["video_sha256"], "video identity")
    frames = json.loads((run / "results.json").read_bytes())["frames"]
    labels = [r for r in manifest["frames"] if r["clip"] == clip]
    check(labels and len(labels) == len(frames), "frame count")
    counts, trace = [], []
    for label, frame in zip(labels, frames, strict=True):
        key = label["id"]
        check(isinstance(key, str) and key.isdigit() and key == frame["id"] and
              label["seconds"] == frame["seconds"], "frame identity")
        image = package / clip / "images" / (key + ".png")
        path = package / clip / "labels" / (key + ".txt")
        check(sha(image) == label["image_sha256"] and sha(path) == label["label_sha256"],
              "frame digest")
        normalized = targets(path)
        from PIL import Image
        with Image.open(image) as im:
            width, height = im.size
        boxes = [[x1 * width, y1 * height, x2 * width, y2 * height]
                 for x1, y1, x2, y2 in normalized]
        check(len(boxes) == len(label["boxes_xyxy"]) and all(
            abs(v-w) < 0.000001 for box, original in zip(boxes, label["boxes_xyxy"], strict=True)
            for v, w in zip(box, original, strict=True)), "annotation mismatch")
        check(label["status"] in ("positive", "negative") and
              bool(boxes) == (label["status"] == "positive"), "status")
        count = evaluate_frame(frame["predictions"], boxes, cfg["match_iou"])
        counts.append(count)
        trace.append(dict(id=key, seconds=frame["seconds"], counts=count,
                          coordinates_review_pending=label["coordinates_review_pending"]))
    return dict(scope="development only; not independent evaluation", clip=clip,
                manifest_sha256=manifest_sha, run_sha256=run_sha,
                match_iou=cfg["match_iou"], metrics=summarize(counts), trace=trace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("package", "run", "clip", "manifest_sha", "run_sha", "output"):
        parser.add_argument(name)
    args = parser.parse_args()
    result = score(Path(args.package), Path(args.run), args.clip, args.manifest_sha, args.run_sha)
    dump(Path(args.output), result)
    print(json.dumps(result["metrics"]))
