import argparse
from collections import Counter
import json
from pathlib import Path

from PIL import Image

from app.p08_package import check, dump, sha
from app.p08_run import video_samples
from app.pilot_metrics import evaluate_frame, summarize
from app.pilot_protocol_adapter import _box


def prepare(run, out, digest, video=None):
    check(sha(run/"complete.json") == digest, "run digest")
    files = json.loads((run/"complete.json").read_bytes())
    for name in ("config.json", "results.json"):
        check(sha(run/name) == files[name], "run changed")
    config = json.loads((run/"config.json").read_bytes())
    video = video or Path(config["input"])
    check(config["mode"] == "video" and sha(video) == config["input_sha256"], "video")
    samples = video_samples(video)
    frames = json.loads((run/"results.json").read_bytes())["frames"]
    out.mkdir(mode=0o700)
    rows = []
    for (key, pts, rgb, _), frame in zip(samples, frames, strict=True):
        check(key == frame["id"] and pts == frame["seconds"], "sample mismatch")
        path = out/f"{key}.png"
        image = Image.fromarray(rgb)
        image.save(path)
        rows.append(dict(id=key, seconds=pts, sha256=sha(path), width=image.width,
                         height=image.height, status="pending", boxes=[], reason="", context=[]))
    dump(out/"labels.json", dict(run_sha256=digest, video_sha256=config["input_sha256"],
                                 annotator="", reviewer="", frames=rows))


def evaluate(run, folder, labels, digest, video=None):
    check(sha(run/"complete.json") == labels["run_sha256"] == digest, "run")
    files = json.loads((run/"complete.json").read_bytes())
    check(sha(run/"results.json") == files["results.json"] and
          sha(run/"config.json") == files["config.json"], "modified run")
    cfg = json.loads((run/"config.json").read_bytes())
    check(cfg["input_sha256"] == labels["video_sha256"], "source")
    check(labels["annotator"].strip() and labels["reviewer"].strip() and
          labels["annotator"].strip() != labels["reviewer"].strip(), "review pending")
    frames = json.loads((run/"results.json").read_bytes())["frames"]
    source = video or Path(cfg["input"])
    check(sha(source) == cfg["input_sha256"], "source changed")
    samples = video_samples(source)
    counts, trace, excluded = [], [], Counter()
    for f, row, sample in zip(frames, labels["frames"], samples, strict=True):
        key = f["id"]
        check(key.isdigit() and row["id"] == key and row["seconds"] == f["seconds"], "identity")
        path = folder/f"{key}.png"
        check(sha(path) == row["sha256"], "image")
        with Image.open(path) as image:
            check(sample[:2] == (key, f["seconds"]) and image.mode == "RGB" and
                  image.tobytes() == sample[2].tobytes(), "decoded frame mismatch")
            check(image.size == (row["width"],row["height"]) == sample[2].shape[:2][::-1], "size")
            boxes = [_box(b,*image.size) for b in row["boxes"]]
        status = row["status"]
        check(status in ("positive","negative","unassessable") and
              bool(boxes) == (status == "positive"), "incomplete labels")
        if status == "unassessable":
            check(row["reason"].strip(), "exclusion reason")
            excluded[row["reason"]] += 1
            continue
        count = evaluate_frame(f["predictions"], boxes, cfg["match_iou"])
        counts.append(count)
        trace.append(dict(id=key, seconds=f["seconds"], context=row["context"], tp_fp_fn=count))
    check(counts, "no assessable frames")
    return dict(scope="development", run=digest, excluded=excluded, assessable=len(counts),
                metrics=summarize(counts), trace=trace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("digest")
    parser.add_argument("--score", type=Path)
    parser.add_argument("--video", type=Path)
    args = parser.parse_args()
    if args.score:
        file = args.folder/"labels.json"
        result = evaluate(args.run, args.folder, json.loads(file.read_bytes()), args.digest, args.video)
        dump(args.score, dict(result, labels_sha256=sha(file)))
    else:
        prepare(args.run, args.folder, args.digest, args.video)
