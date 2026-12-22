"""Package explicitly approved, corrected candidates without altering their sources."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

from app.p08_package import TARGET_POLICY, check, dump, hold_index, materialize, sha


def package(candidate_inputs, queue_file, decisions_file, reconciliation, output, queue_sha, decisions_sha):
    check(candidate_inputs and sha(queue_file) == queue_sha and sha(decisions_file) == decisions_sha,
          "input digest")
    queue = json.loads(queue_file.read_bytes())
    sources = {r["source_id"]: r for r in queue}
    check(len(sources) == len(queue), "duplicate source")
    rows, candidate_roots = {}, []
    for candidate_path, digest in candidate_inputs:
        root = candidate_path.resolve(strict=True)
        check(sha(root / "manifest.json") == digest, "candidate digest")
        candidate = json.loads((root / "manifest.json").read_bytes())
        check(candidate["purpose"] == "quarantined review candidates; not approved for training" and
              candidate.get("annotation_policy") == TARGET_POLICY and candidate["queue_sha256"] == queue_sha,
              "candidate policy")
        candidate_roots.append(root)
        for item in candidate["records"]:
            check(item["source_id"] not in rows, "duplicate candidate")
            rows[item["source_id"]] = (item, root, digest, candidate["report_sha256"])
    decisions = json.loads(decisions_file.read_bytes())
    check(isinstance(decisions, list) and decisions, "empty decisions")
    blocked_hashes, blocked_ids = hold_index(reconciliation)
    selected, seen = [], set()
    for decision in decisions:
        key = decision["source_id"]
        check(key in rows and key in sources and key not in seen, "source")
        seen.add(key)
        (item, root, candidate_sha, report_sha), source = rows[key], sources[key]
        check(item["status"] in ("positive", "negative") and
              item["image_sha256"] == source["image_sha256"] and
              item["original_label_sha256"] == source["label_sha256"] and
              item["split"] == source["split"] in ("train", "valid"), "lineage")
        check(source["reason"] in ("UNKNOWN_D3_dry_review_held", "UNKNOWN_D2_dry_review_rights_group"),
              "source status")
        check(key.removeprefix("d3:") not in blocked_ids and
              item["image_sha256"] not in blocked_hashes, "HOLD")
        check(decision["candidate_manifest_sha256"] == candidate_sha and
              decision["image_sha256"] == item["image_sha256"] and
              decision["label_sha256"] == item["label_sha256"] and
              decision["decision"] == "approved_pothole_complete" and
              decision.get("annotation_policy") == TARGET_POLICY and decision["hold"] is False and
              decision["rights_ref"].strip() and decision["review_ref"].strip(), "approval")
        check(not key.startswith("d2:") or source["original_split"] is None, "original split")
        original = source["original_split"]
        if original is None:
            check(key.startswith("d2:") and item["split"] == "train" and
                  decision["original_split"] == "unsplit" and decision["origin_ref"].strip(),
                  "origin evidence")
            original = decision["original_split"]
        check(original == decision["original_split"] and
              (original in ("train", "valid") or
               (original == "unsplit" and key.startswith("d2:") and item["split"] == "train")),
              "original split")
        check(item["status"] != "negative" or decision.get("negative_reviewed") is True, "negative review")
        group = decision["group"]
        check(isinstance(group, str) and group.strip() == group and group and
              not group.lower().startswith("unknown"), "group")
        key_id = "i" + hashlib.sha256(key.encode()).hexdigest()
        selected.append((item, source, decision, original, key_id, root, candidate_sha, report_sha))
    output = output.resolve()
    check(not output.exists() and all(not output.is_relative_to(root) for root in candidate_roots), "output")
    output.mkdir(mode=0o700)
    stage = output / "staging"
    stage.mkdir(mode=0o700)
    records = []
    for item, source, decision, original, key_id, root, candidate_sha, report_sha in selected:
        split = item["split"]
        record = dict(id=key_id, source_id=item["source_id"], split=split, original_split=original,
                      group=decision["group"], decision=decision["decision"], annotation_policy=TARGET_POLICY,
                      hold=False, rights_ref=decision["rights_ref"], review_ref=decision["review_ref"],
                      negative_reviewed=decision.get("negative_reviewed") is True, boxes=item["boxes"],
                      candidate_manifest_sha256=candidate_sha,
                      review_report_sha256=report_sha,
                      prefill_review_sha256=item.get("prefill_review_sha256"),
                      original_label_sha256=item["original_label_sha256"])
        if source["original_split"] is None:
            record["origin_ref"] = decision["origin_ref"]
        for kind, suffix in (("image", ".jpg"), ("label", ".txt")):
            candidate_path = root / item[kind]
            old = candidate_path.resolve(strict=True)
            check(not candidate_path.is_symlink() and old.is_relative_to(root) and
                  sha(old) == item[kind + "_sha256"], "candidate file")
            rel = f"{split}/{kind}s/{key_id}{suffix}"
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with old.open("rb") as inp, target.open("xb") as out:
                shutil.copyfileobj(inp, out)
            check(sha(target) == item[kind + "_sha256"], "copy")
            record[kind], record[kind + "_sha256"] = rel, sha(target)
        records.append(record)
    approval = output / "approved.json"
    dump(approval, dict(purpose="development", **{"class": "pothole"},
                        annotation_policy=TARGET_POLICY, records=records))
    release = materialize(stage, sha(approval), output / "data", reconciliation, approval=approval)
    archive = output / "dataset.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted((output / "data").rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(output / "data").as_posix())
    with zipfile.ZipFile(archive) as z:
        check(z.testzip() is None, "zip integrity")
    dump(output / "digests.json", dict(release_sha256=release, archive_sha256=sha(archive),
                                       decisions_sha256=decisions_sha,
                                       candidate_sha256=[digest for _, digest in candidate_inputs]))
    return sha(archive), release


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", nargs=2, action="append", required=True, metavar=("FOLDER", "SHA256"))
    for name in ("queue", "decisions", "reconciliation", "output", "queue_sha", "decisions_sha"):
        parser.add_argument(name)
    a = parser.parse_args()
    print(package([(Path(path), digest) for path, digest in a.candidate], Path(a.queue), Path(a.decisions),
                  Path(a.reconciliation), Path(a.output), a.queue_sha, a.decisions_sha))
