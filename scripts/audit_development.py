import collections
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pair(root, item):
    split = item["split"]
    stem = Path(item["image"]).stem
    require(split in ("train", "valid") and stem and "/" not in stem, "split")
    for field, suffix in (("image", ".jpg"), ("label", ".txt")):
        name = f"{split}/{field}s/{stem}{suffix}"
        require(name == item[field], "pair")
        path = root / name
        require(path.resolve(strict=True) == path and digest(path) == item[field+"_sha256"], "hash/path")
    lines = (root / item["label"]).read_text().splitlines()
    require(len(lines) == item["boxes"], "count")
    for line in lines:
        parts = line.split()
        require(len(parts) == 5 and parts[0] == "0", "class")
        x, y, w, h = map(float, parts[1:])
        require(0 <= x-w/2 < x+w/2 <= 1 and 0 <= y-h/2 < y+h/2 <= 1, "box")
    with Image.open(root / item["image"]) as image:
        require(image.getexif().get(274, 1) == 1, "orientation")
        rgb = image.convert("RGB")
        pixel = hashlib.sha256(str(rgb.size).encode()+rgb.tobytes()).hexdigest()
        grey = np.asarray(rgb.convert("L").resize((32, 32), Image.Resampling.LANCZOS))
        basis = np.cos(np.pi * np.outer(np.arange(8), np.arange(32)+.5)/32)
        freq = basis @ grey @ basis.T
        return pixel, int.from_bytes(np.packbits(freq > np.median(freq)).tobytes(), "big")


def main(out):
    home = Path.home() / "output"
    base = home / "pothole-preparation/autonomous-v2"
    root = base / "integration/combined-v1"
    inputs = {}

    def read(path, expected=None):
        inputs[str(path)] = actual = digest(path)
        require(not expected or actual == expected, str(path))
        return json.loads(path.read_bytes())

    combined = read(root / "manifest.json", "eb4cac051bc034ae25bf3ae565f2e047d73f4d5e201761b9ed51c2a35b950648")
    rec = read(home / "hold-reconciliation-recovered-20261213/reconciliation-verified.json",
               "6d953727249ecaf8a4141fbe0483e8ab6dd7dd714c9661562946ca81fca5d3b2")
    for source in rec["input_metadata"]:
        read(Path(source["path"]), source["sha256"])
    ledger = read(home / "p08-combined-quarantine-20261211-1/manifest.json",
                  "592b4ed5b311c8e2ef8dab0f98843bbc1e35f51cd9055b88654bec1304976968")
    holds = {x["ledger_id"]: x for x in rec["holds"]}
    require(len(holds) == len(ledger["records"]) == 62 and
            all(x["status"] == holds[x["id"]]["status"] == "HOLD" for x in ledger["records"]), "ledger")
    holds = {k.removeprefix("d3:"): v for k, v in holds.items()}
    hashes = {h["recorded_image_sha256"]: k for k, h in holds.items()}
    require(len(hashes) == 62 and None not in hashes, "HOLD identities")
    inventory = {r["manifest_id"]: r for r in rec["inventory_records"]}
    rows = [r for r in combined["items"] if r["split"] in ("train", "valid")]
    require(len(rows) == len(inventory) == len({r["id"] for r in rows}) == 1381, "coverage")

    def upstream(name):
        path = base / name
        return {r["id"]: r for r in read(path, combined["inputs_sha256"][str(path)])["items"]}

    d2 = upstream("dataset2/canonical-ledger.json")
    d3 = upstream("dataset3/manifest.json")
    decisions = home / "p08-d3-inventory-20261211-1/inventory.jsonl"
    inputs[str(decisions)] = digest(decisions)
    reviews = {r["id"]: r for r in map(json.loads, decisions.read_text().splitlines())}
    for path in [decisions.with_name("README.md"), home / "p08-d2-membership-ledger-20261210/ledger.json"]:
        inputs[str(path)] = digest(path)
    audit = []
    for r in rows:
        key = r["id"]
        inv = inventory[key]
        require(all(r[k] == inv[k] for k in ("split", "image", "label")), "inventory")
        match = hashes.get(r["image_sha256"])
        require(match == (key if key in holds else None), "HOLD id/hash disagreement")
        if match:
            require(holds[match]["recorded_label_sha256"] == r["label_sha256"], "HOLD label")
        if key.startswith("d2:"):
            entry = d2[key]
            require(entry["status"] == "included" and entry["review"]["decision"] in ("approve", "revise")
                    and r["split"] == "train", "D2 review")
            src, original, proxy = entry["output"], None, None
            reason = "UNKNOWN_D2_dry_review_rights_group"
            if entry["review"]["decision"] == "revise":
                reason = "UNKNOWN_D2_revise"
        else:
            ident = key.removeprefix("d3:")
            src = d3[ident]
            original, proxy = src["original_split"], src["source_proxy"]
            require(src["split"] == r["split"] and src["component"] == r["component"], "D3 split")
            reason = "EXCLUDED_original_test"
            if original in ("train", "valid"):
                review = reviews[ident]
                require(review["status"] == "hold_dry_target_and_full_image_review" and
                        review["prior_review"]["decision"] == "approve" and
                        review["original_split"] == original and
                        all(review[k+"_snapshot"] == r[k] for k in ("image_sha256", "label_sha256")), "D3 review")
                reason = "UNKNOWN_D3_dry_review_held"
        require(all(src[k] == r[k] for k in ("image_sha256", "label_sha256", "boxes")), "lineage")
        row = dict(id=key, original=original, assigned=r["split"], group=r["component"],
                   proxy=proxy, reason="HOLD" if match else reason, image=r["image_sha256"],
                   label=r["label_sha256"], eligible=False)
        if not match and reason.startswith("UNKNOWN"):
            try:
                row["rgb"], row["phash"] = pair(root, r)
            except ValueError as error:
                row["invalid"] = str(error)
        audit.append(row)

    checked = [r for r in audit if "rgb" in r]
    collisions = collections.defaultdict(list)
    for a in checked:
        if a["assigned"] != "valid":
            continue
        for b in checked:
            if b["assigned"] != "train":
                continue
            for k in ("image", "rgb", "group", "proxy"):
                if a[k] and a[k] != "unknown-no-mp4-prefix" and a[k] == b[k]:
                    collisions[k].append([a["id"], b["id"]])
            distance = (a["phash"] ^ b["phash"]).bit_count()
            if distance <= 4:
                collisions["phash"].append([a["id"], b["id"], distance])
    stats = dict(counts=collections.Counter(r["reason"] for r in audit),
                 invalid=collections.Counter(r["invalid"] for r in audit if "invalid" in r),
                 checked=collections.Counter(r["assigned"] for r in checked),
                 unknown_proxy=sum(r["proxy"] == "unknown-no-mp4-prefix" for r in checked),
                 original_test=sum(r["original"] == "test" for r in audit),
                 cross={k:len(v) for k,v in collisions.items()}, eligible=0)
    with out.open("x") as stream:
        json.dump(dict(inputs=inputs, stats=stats, rows=audit, cross=collisions), stream, indent=2)
    print(stats, digest(out))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
