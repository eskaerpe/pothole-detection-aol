import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from PIL import Image

from app.pilot_metrics import box_iou

TARGET_POLICY = "pothole-wet-dry-v1"


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)


def inventory(root):
    files = {}
    for p in root.rglob("*"):
        check(not p.is_symlink() and (p.is_dir() or p.is_file()), "unsafe entry")
        if p.is_file() and p != root / "release.json":
            files[p.relative_to(root).as_posix()] = sha(p)
    return files


def targets(path):
    boxes = []
    for line in path.read_text().splitlines():
        parts = line.split()
        check(len(parts) == 5 and parts[0] == "0", "class")
        x, y, w, h = map(float, parts[1:])
        box = (x-w/2, y-h/2, x+w/2, y+h/2)
        check(0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1, "box")
        boxes.append(box)
    return boxes


def validate(root, manifest):
    check(manifest["purpose"] in ("development", "validation") and manifest["class"] == "pothole", "scope")
    check(manifest.get("annotation_policy") == TARGET_POLICY, "annotation policy")
    groups, seen, ids, origins = {}, set(), set(), set()
    for r in manifest["records"]:
        split, key, group = r["split"], r["id"], r["group"]
        check(split in ("train", "valid"), "split")
        original = r["original_split"]
        is_d2 = r["source_id"].startswith("d2:")
        check((is_d2 and original == "unsplit" and split == "train" and
               isinstance(r.get("origin_ref"), str) and r["origin_ref"].strip()) or
              (not is_d2 and original in ("train", "valid")), "original split")
        check(r["decision"] == "approved_pothole_complete" and r.get("annotation_policy") == TARGET_POLICY and r["hold"] is False and
              r["rights_ref"].strip() and r["review_ref"].strip(), "review")
        check(key not in ids and re.fullmatch("[A-Za-z0-9_-]+", key), "id")
        ids.add(key)
        origin = r["source_id"].removeprefix("d3:")
        check(origin and origin.strip() == origin and origin not in origins, "source")
        origins.add(origin)
        check(group and group.strip() == group and not group.lower().startswith("unknown")
              and groups.setdefault(group, split) == split, "group")
        for field, suffix in (("image", ".jpg"), ("label", ".txt")):
            name = f"{split}/{field}s/{key}{suffix}"
            path = root / name
            check(r[field] == name and path.resolve(strict=True) == path and
                  sha(path) == r[field+"_sha256"], "pair/hash")
        boxes = targets(root / r["label"])
        check(len(boxes) == r["boxes"] and (boxes or r.get("negative_reviewed") is True), "label")
        with Image.open(root / r["image"]) as image:
            check(image.format == "JPEG" and image.getexif().get(274, 1) == 1 and
                  image.width * image.height <= 16000000, "image")
            rgb = image.convert("RGB")
            pixel = hashlib.sha256(str(rgb.size).encode()+rgb.tobytes()).digest()
            check(pixel not in seen, "duplicate")
            seen.add(pixel)
    required = {"valid"} if manifest["purpose"] == "validation" else {"train", "valid"}
    check(set(groups.values()) == required, "unexpected split inventory")


def hold_index(path):
    check(sha(path) == "6d953727249ecaf8a4141fbe0483e8ab6dd7dd714c9661562946ca81fca5d3b2", "HOLD snapshot")
    rows = json.loads(path.read_bytes())["holds"]
    return ({h["recorded_image_sha256"] for h in rows},
            {h["ledger_id"].removeprefix("d3:") for h in rows})


def materialize(source, trusted, destination, reconciliation, *, approval=None):
    source = Path(source).resolve(strict=True)
    path = Path(approval) if approval is not None else source / "approved.json"
    check(not path.is_symlink() and sha(path) == trusted, "approval digest")
    manifest = json.loads(path.read_bytes())
    blocked, ids = hold_index(reconciliation)
    for row in manifest["records"]:
        check(row["image_sha256"] not in blocked and
              row["source_id"].removeprefix("d3:") not in ids, "HOLD")
    validate(source, manifest)
    dest = Path(destination).resolve()
    check(not dest.exists() and not dest.is_relative_to(source), "new output outside source")
    temp = Path(tempfile.mkdtemp(prefix=".incomplete-", dir=dest.parent))
    for row in manifest["records"]:
        for kind in ("image", "label"):
            target = temp / row[kind]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / row[kind], target)
            check(sha(target) == sha(source / row[kind]) == row[kind+"_sha256"], "copy")
    validate(temp, manifest)
    dump(temp / "release.json", dict(data=manifest, files=inventory(temp), approval=trusted))
    digest = sha(temp / "release.json")
    os.rename(temp, dest)
    return digest


def load_data(root, trusted, *, purpose=None):
    root = Path(root).resolve(strict=True)
    path = root / "release.json"
    check(not path.is_symlink() and sha(path) == trusted, "release")
    release = json.loads(path.read_bytes())
    if purpose:
        check(release["data"]["purpose"] == purpose, "wrong package purpose")
    if release["data"]["purpose"] == "validation":
        check(all(r["split"] == "valid" for r in release["data"]["records"]), "validation only")
    check(set(release["files"]) == {r[k] for r in release["data"]["records"]
                                   for k in ("image","label")}, "unlisted data")
    for p in root.rglob("*"):
        check(not p.is_symlink() and (p.is_dir() or p == path or
              p.relative_to(root).as_posix() in release["files"]), "unlisted path")
    validate(root, release["data"])
    check(inventory(root) == release["files"], "inventory")
    return release["data"]["records"]


def ap(frames, threshold):
    total = sum(len(f["targets"]) for f in frames)
    if not total:
        return None
    ranked = sorted((-score, i, j, box) for i, f in enumerate(frames)
                    for j, (score, box) in enumerate(f["predictions"]))
    available = [list(enumerate(f["targets"])) for f in frames]
    curve, tp = [], 0
    for rank, (_, i, _, box) in enumerate(ranked, 1):
        best = max(available[i], key=lambda t: box_iou(t[1], box), default=None)
        if best and box_iou(best[1], box) >= threshold:
            available[i].remove(best)
            tp += 1
        curve.append((tp/total, tp/rank))
    return sum(max((p for r,p in curve if r >= k/100), default=0) for k in range(101))/101
