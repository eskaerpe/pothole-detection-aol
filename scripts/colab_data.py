import argparse
from collections import Counter
import json
from pathlib import Path
import zipfile

from app.p08_package import TARGET_POLICY, check, dump, materialize, sha


HOME = Path.home() / "output"
ROOT = HOME / "pothole-preparation/autonomous-v2/integration/combined-v1"
HOLD = HOME / "hold-reconciliation-recovered-20261213/reconciliation-verified.json"
AUDIT = HOME / "astra-2DPYVH/audit.json"


def review_rows():
    check(sha(AUDIT) == "ff863209e2c9e351cebc1e73cc557c991a528673089d39eabd705bd8de2b4566", "audit")
    audit = json.loads(AUDIT.read_bytes())
    for name, digest in audit["inputs"].items():
        check(sha(Path(name)) == digest, "stale input " + name)
    sources = {r["id"]: r for r in json.loads((ROOT/"manifest.json").read_bytes())["items"]
               if r["split"] in ("train", "valid")}
    rows = []
    for entry in audit["rows"]:
        if "rgb" not in entry or entry["reason"] == "UNKNOWN_D2_revise":
            continue
        item = sources[entry["id"]]
        check(entry["original"] in ("train", "valid", None) and
              item["split"] == entry["assigned"] and item["image_sha256"] == entry["image"]
              and item["label_sha256"] == entry["label"], "lineage")
        proxy = entry["proxy"]
        priority = (0 if item["split"] == "valid" else 2) + int(not proxy or proxy.startswith("unknown"))
        rows.append(dict(priority=priority, source_id=item["id"], id=Path(item["image"]).stem,
                         original_split=entry["original"], component=entry["group"], proxy=proxy,
                         reason=entry["reason"], **{k:item[k] for k in
                         ("image","label","image_sha256","label_sha256","boxes","split")}))
    return sorted(rows, key=lambda r:(r["priority"], r["component"] or "", r["id"]))


def approved(rows, decisions, purpose):
    source = {r["source_id"]:r for r in rows}
    records = []
    for decision in decisions:
        key = decision["source_id"]
        check(key in source, "outside review queue")
        item = source.pop(key)
        check(decision["decision"] == "approved_pothole_complete" and
              decision.get("annotation_policy") == TARGET_POLICY and decision["hold"] is False
              and decision["image_sha256"] == item["image_sha256"]
              and decision["label_sha256"] == item["label_sha256"], "unresolved review")
        check(not key.startswith("d2:") or item["original_split"] is None, "original split")
        check(item["original_split"] in ("train","valid") or
              (item["original_split"] is None and key.startswith("d2:") and item["split"] == "train" and
               decision["original_split"] == "unsplit" and decision["origin_ref"].strip()),
              "origin evidence")
        check(purpose == "development" or item["split"] == "valid", "validation scope")
        record = {k:item[k] for k in ("source_id","id","image","label","image_sha256","label_sha256","boxes","split")}
        original = item["original_split"] or decision["original_split"]
        check(original in ("train", "valid") or
              (original == "unsplit" and key.startswith("d2:") and item["split"] == "train" and
               decision["origin_ref"].strip()), "unverified original split")
        record.update(original_split=original)
        record.update({k:decision[k] for k in ("decision","annotation_policy","group","rights_ref","review_ref","hold")})
        record["negative_reviewed"] = decision.get("negative_reviewed") is True
        if not item["original_split"]:
            record["origin_ref"] = decision["origin_ref"]
        records.append(record)
    check(records, "no approved pairs")
    return {"purpose":purpose,"class":"pothole","annotation_policy":TARGET_POLICY,"records":records}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--purpose", choices=["validation","development"], default="validation")
    parser.add_argument("--decisions", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    rows = review_rows()
    out = args.out.resolve()
    check(not out.is_relative_to(ROOT), "output inside source")
    out.mkdir(mode=0o700)
    dump(out/"review.json", rows)
    print(Counter(r["priority"] for r in rows), sha(out/"review.json"))
    if args.decisions is None:
        return
    check(sha(args.decisions) == args.sha256, "decision digest")
    manifest = approved(rows, json.loads(args.decisions.read_bytes()), args.purpose)
    path = out/"approved.json"
    dump(path, manifest)
    data = out/"data"
    digest = materialize(ROOT, sha(path), data, HOLD, approval=path)
    archive = out/"dataset.zip"
    with zipfile.ZipFile(archive, "x") as z:
        for file in sorted(data.rglob("*")):
            if file.is_file():
                z.write(file, file.relative_to(data).as_posix())
    with zipfile.ZipFile(archive) as z:
        check(z.testzip() is None, "archive damaged")
    print("release", digest, "dataset.zip", sha(archive))


if __name__ == "__main__":
    main()
