#!/usr/bin/env python3
"""Create a small, unreviewed threshold-sensitivity sample from dataset 1."""
import csv
import io
import json
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent / 'data'
OUTPUT = ROOT / "datasets/curation-v3-mask-review-samples"
THRESHOLDS = (63, 127, 191)


def probe(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames,avg_frame_rate,duration", "-of", "json", str(path)], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)["streams"][0]


def frame(path, index):
    result = subprocess.run(["ffmpeg", "-v", "error", "-threads", "1", "-i", str(path), "-vf", f"select=eq(n\\,{index})", "-fps_mode", "passthrough", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-threads", "1", "pipe:1"], check=True, capture_output=True)
    if not result.stdout:
        raise RuntimeError(f"No decoded frame {index}: {path}")
    return Image.open(io.BytesIO(result.stdout)).convert("RGB")


def main():
    pairs = list(csv.DictReader((ROOT / "datasets/curation-v1/dataset_1_video_pairs.csv").open(newline="")))
    OUTPUT.mkdir(parents=False, exist_ok=False)
    (OUTPUT / "previews").mkdir()
    rows = []
    for split in ("train", "val", "test"):
        group = sorted((x for x in pairs if x["split"] == split and x["rgb"] and x["mask"]), key=lambda x: x["id"])
        if len(group) < 3:
            raise RuntimeError(f"Fewer than three video pairs in {split}")
        for pair in (group[0], group[len(group)//2], group[-1]):
            rgb_path, mask_path = ROOT / pair["rgb"], ROOT / pair["mask"]
            rgb_info, mask_info = probe(rgb_path), probe(mask_path)
            keys = ("width", "height", "nb_frames", "avg_frame_rate")
            if any(rgb_info.get(k) != mask_info.get(k) for k in keys) or not rgb_info.get("nb_frames"):
                raise RuntimeError(f"Video metadata mismatch or missing frame count: {pair}, {rgb_info}, {mask_info}")
            count = int(rgb_info["nb_frames"])
            for index in sorted({0, count//2, count-1}):
                rgb, mask = frame(rgb_path, index), frame(mask_path, index)
                if rgb.size != mask.size:
                    raise RuntimeError(f"Frame dimension mismatch: {pair}, frame {index}")
                gray = np.asarray(mask.convert("L"))
                original = np.asarray(rgb).copy()
                canvas = Image.new("RGB", (rgb.width * 3, rgb.height + 48), "white")
                draw = ImageDraw.Draw(canvas)
                for col, threshold in enumerate(THRESHOLDS):
                    selected = gray > threshold
                    out = original.copy()
                    out[selected] = (out[selected].astype(np.float32) * 0.55 + np.array([255, 0, 0]) * 0.45).astype(np.uint8)
                    preview = Image.fromarray(out)
                    ys, xs = np.where(selected)
                    box = None
                    if xs.size:
                        box = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))
                        ImageDraw.Draw(preview).rectangle(box, outline="yellow", width=3)
                    canvas.paste(preview, (col * rgb.width, 48))
                    draw.text((col * rgb.width + 8, 8), f"gray > {threshold}: {int(selected.sum())} pixels; yellow = overall extent", fill="black")
                    rows.append({"split": split, "video_id": pair["id"], "frame_index_zero_based": index, "frame_count": count, "fps": rgb_info["avg_frame_rate"], "rgb_path": pair["rgb"], "mask_path": pair["mask"], "width": rgb.width, "height": rgb.height, "threshold_gray_gt": threshold, "foreground_pixels": int(selected.sum()), "foreground_fraction": f"{selected.mean():.8f}", "bbox_xyxy_inclusive": " ".join(map(str, box)) if box else "", "preview": f"previews/{split}_{pair['id']}_frame{index:04d}.jpg", "review_status": "unreviewed"})
                canvas.save(OUTPUT / rows[-1]["preview"], quality=88)
    with (OUTPUT / "thresholds.csv").open("x", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (OUTPUT / "README.md").write_text("# Dataset 1 mask conversion samples\n\nUnreviewed diagnostics only, not validated labels or a training dataset. Three videos per original split (first/middle/last ID), three frame indices (first/middle/last) per pair; low/high thresholds demonstrate sensitivity, not recommended settings. Thresholds use decoded mask PIL grayscale strictly greater than the stated value. Red = selected pixels; yellow = one overall inclusive pixel bounding extent, which can merge separate objects. Blank extent means no foreground at that threshold; it is not a verified negative. Matching frame indices and equal video metadata do not prove temporal alignment, mask semantics, annotation quality, or split independence. Compressed video masks may have artifacts. Examine overlays against source video and obtain human review before any conversion or use. No connected-component extraction or YOLO labels are produced.\n")
    print(json.dumps({"output": str(OUTPUT.relative_to(ROOT)), "videos": len({(r["split"], r["video_id"]) for r in rows}), "frames": len(rows)//len(THRESHOLDS), "threshold_rows": len(rows), "rows_by_split": dict(Counter(r["split"] for r in rows))}, indent=2))


if __name__ == "__main__":
    main()
