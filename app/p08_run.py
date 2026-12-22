import json
import math
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time

import numpy as np
from PIL import Image

from app.p08_package import ap, check, dump, inventory, load_data, sha, targets
from app.pilot_metrics import evaluate_frame, summarize
from app.pilot_onnx import preprocess, postprocess


def video_samples(path):
    check(path.suffix.lower() == ".mp4" and 0 < path.stat().st_size <= 100_000_000, "video size")
    opts = ["-v", "error", "-protocol_whitelist", "file", "-max_pixels", "2073600", "-f", "mov"]
    header = subprocess.run(["ffprobe", *opts, "-select_streams", "v:0", "-show_entries",
        "stream=width,height,duration,nb_frames,codec_name", "-of", "json", str(path)],
        capture_output=True, timeout=10, check=True)
    streams = json.loads(header.stdout).get("streams", [])
    check(not header.stderr and len(streams) == 1, "video stream")
    s = streams[0]
    check(s.get("codec_name") == "h264" and 0 < s.get("width",0) <= 1920
          and 0 < s.get("height",0) <= 1080 and 0 < float(s.get("duration",0)) <= 60
          and 0 < int(s.get("nb_frames",0)) <= 3600, "video limits")
    probe = subprocess.run(["ffprobe", *opts, "-select_streams", "v:0",
        "-read_intervals", "%+#3601", "-show_entries",
        "stream=width,height,duration,nb_frames,codec_name:frame=best_effort_timestamp_time,width,height",
        "-of", "json", str(path)], capture_output=True, timeout=30, check=True)
    check(not probe.stderr, "probe")
    meta = json.loads(probe.stdout)
    stream, frames = meta["streams"][0], meta["frames"]
    width, height = stream["width"], stream["height"]
    duration = float(stream["duration"])
    check(stream["codec_name"] == "h264" and 0 < duration <= 60 and
          0 < width <= 1920 and 0 < height <= 1080 and
          0 < len(frames) == int(stream["nb_frames"]) <= 3600, "video limits")
    times = [float(f["best_effort_timestamp_time"]) for f in frames]
    check(all(math.isfinite(t) and f["width"] == width and f["height"] == height
              for t, f in zip(times, frames)) and
          all(a < b for a,b in zip(times, times[1:])) and times[-1]-times[0] <= duration, "PTS")
    offsets = [t-times[0] for t in times]
    chosen = sorted({min(range(len(times)), key=lambda i: abs(offsets[i]-t))
                     for t in range(0, math.ceil(duration), 2)})
    select = "+".join(f"eq(n\\,{i})" for i in chosen)
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(["ffmpeg", *opts, "-xerror", "-noautorotate", "-threads", "1",
            "-i", str(path), "-map", "0:v:0", "-vf", "select="+select, "-vsync", "0",
            "-frames:v", str(len(chosen)), "-threads", "1", tmp+"/%03d.png"],
            timeout=60, capture_output=True, check=True)
        check(not result.stderr and len(list(Path(tmp).glob("*.png"))) == len(chosen), "decode")
        samples = []
        for n, i in enumerate(chosen, 1):
            with Image.open(Path(tmp) / f"{n:03d}.png") as image:
                check(image.size == (width,height), "resolution")
                samples.append((str(i), offsets[i], np.asarray(image.convert("RGB")), None))
        return samples


def images(root, records):
    for r in records:
        if r["split"] != "valid":
            continue
        with Image.open(root / r["image"]) as image:
            scale = image.size * 2
            boxes = [[v*s for v,s in zip(box,scale)] for box in targets(root / r["label"])]
            yield r["id"], None, np.asarray(image.convert("RGB")), boxes


def score(samples, predict, match):
    frames, counts = [], []
    for key, pts, rgb, truth in samples:
        start = time.perf_counter()
        predictions = predict(rgb)
        frame = dict(id=key, seconds=pts, predictions=predictions, targets=truth,
                     detector_seconds=time.perf_counter()-start)
        if truth is not None:
            count = evaluate_frame(predictions, truth, match)
            frame["tp_fp_fn"] = count
            counts.append(count)
        frames.append(frame)
    check(frames and len(counts) in (0, len(frames)), "coverage")
    metrics = None
    if counts:
        values = [ap(frames, k/100) for k in range(50, 100, 5)]
        metrics = dict(**summarize(counts), ap50=values[0],
                       map50_95=sum(values)/10 if values[0] is not None else None)
    return dict(frames=frames, metrics=metrics)


def run(config, output):
    started = time.perf_counter()
    mode = config["mode"]
    check(mode in ("baseline", "video", "train", "export", "compare") and
          config.get("approved") == mode and all(config[k].strip() for k in
          ("authorization_ref", "license_ref", "class_ref", "operator")), "approval")
    model = Path(config["model"]).resolve(strict=True)
    pin = json.loads((Path(__file__).parents[1]/"models/pothole-baseline.json").read_bytes())
    extension = ".pt" if mode in ("train", "export") else ".onnx"
    candidate = next(r for r in pin["files"] if r["path"].endswith(extension))
    if mode in ("export", "compare"):
        check(config["training_record_ref"].strip(), "training provenance")
        candidate = dict(sha256=config["trained_sha256"], bytes=config["trained_bytes"])
    check(model.suffix == extension and sha(model) == candidate["sha256"] and
          model.stat().st_size == candidate["bytes"], "model identity")
    root = model if mode == "export" else Path(config["input"]).resolve(strict=True)
    dest = Path(output).resolve()
    check(not dest.is_relative_to(root) and not dest.is_relative_to(Path(__file__).parents[1])
          and not dest.exists(), "output")
    if mode == "video":
        check(config["domain"] in ("walking", "dashcam", "unconfirmed") and config["trip"].strip()
              and sha(root) == config["input_sha256"], "video identity")
        samples = video_samples(root)
    elif mode != "export":
        purpose = "development" if mode == "train" else "validation"
        records = load_data(root, config["input_sha256"], purpose=purpose)
        if mode == "train":
            check(any(r["split"] == "train" for r in records), "training split required")
        samples = images(root, records)
    dest.mkdir(mode=0o700)
    dump(dest/"config.json", config)
    if mode in ("train", "export"):
        check(config["baseline_gap_ref"].strip() and config["colab_approval_ref"].strip(), "training gate")
        import google.colab
        os.environ.update(YOLO_AUTOINSTALL="false", YOLO_OFFLINE="true")
        import ultralytics
        check(ultralytics.__version__ == "8.4.7", "version")
        import shutil
        work = dest/"scratch"
        work.mkdir()
        local = Path(shutil.copyfile(model, work/"baseline.pt"))
        check(sha(local) == candidate["sha256"], "PT copy")
        detector = ultralytics.YOLO(str(local))
        if mode == "train":
            for split in ("train", "valid"):
                shutil.copytree(root/split, work/split)
            yaml = work/"data.yaml"
            dump(yaml, dict(path=str(work), train="train/images", val="valid/images", names=["pothole"]))
            detector.train(data=str(yaml), project=str(dest), name="tune", epochs=5,
                           imgsz=640, batch=4, device=0, seed=42, workers=0, amp=False,
                           plots=False, mosaic=0)
            check((dest/"tune/weights/best.pt").is_file(), "checkpoint")
        else:
            exported = detector.export(format="onnx", imgsz=640, device="cpu", simplify=False, opset=17)
            check(Path(exported).is_file(), "export")
    else:
        confidence, nms, match = (config[k] for k in ("confidence", "nms_iou", "match_iou"))
        check(0 <= confidence <= 1 and 0 <= nms <= 1 and 0 < match <= 1, "thresholds")
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])

        def predict(rgb):
            tensor, transform = preprocess(rgb)
            raw, = session.run(None, {session.get_inputs()[0].name:tensor})
            return postprocess(raw, transform, confidence, nms)

        result = score(samples, predict, match)
        result.update(python=platform.python_version(), platform=platform.platform(),
                      onnxruntime=ort.__version__, providers=session.get_providers(),
                      elapsed=time.perf_counter()-started)
        dump(dest/"results.json", result)
    dump(dest/"complete.json", inventory(dest))
    return sha(dest/"complete.json")
