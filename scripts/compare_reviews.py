import argparse
import json
from pathlib import Path

from app.p08_package import check, dump, sha
from app.pilot_protocol_adapter import _box


def compare(template, first, second):
    check(template["frames"], "empty template")
    people = [r["annotator"].strip() for r in (first, second)]
    check(all(people) and people[0].casefold() != people[1].casefold(), "two separate annotators required")
    for review in (first, second):
        for key in ("video_sha256", "run_sha256"):
            check(template[key] == review[key], "different source")
    conflicts = []
    for base, a, b in zip(template["frames"],first["frames"],second["frames"],strict=True):
        for row in (a,b):
            check(all(row[k] == base[k] for k in ("id","seconds","width","height","sha256")), "frame mismatch")
            check(row["status"] in ("positive","negative","unassessable") and
                  (row["status"] == "positive") == bool(row["boxes"]), "unfinished frame")
            if row["status"] == "unassessable":
                check(row["reason"].strip(), "missing reason")
            for box in row["boxes"]:
                _box(box, base["width"], base["height"])
        fields = [k for k in ("status","reason","context") if a[k] != b[k]]
        if a["boxes"] != b["boxes"]:
            fields.append("boxes")
        if fields:
            conflicts.append(dict(id=base["id"], seconds=base["seconds"], differences=fields,
                                  first=a, second=b))
    return dict(annotators=people, frames=len(template["frames"]), conflicts=conflicts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("template","first","second","output"):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    paths = [args.template,args.first,args.second]
    report = compare(*(json.loads(p.read_bytes()) for p in paths))
    report["input_sha256"] = [sha(p) for p in paths]
    dump(args.output,report)
    print(len(report["conflicts"]), "/", report["frames"])
