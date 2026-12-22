#!/usr/bin/env python3
"""Produce a small, unverified dataset-1 mask-to-box review sample, not training labels."""
import csv
import io
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent / 'data'
OUT = ROOT / 'datasets/candidate-mask-bbox-qa-20261117'


def components(gray, threshold):
    parent, runs, previous = [], [], []
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for y, row in enumerate(gray > threshold):
        edges = np.flatnonzero(np.diff(np.r_[False, row, False].astype(np.int8)))
        current = []
        for x0, x1 in zip(edges[::2], edges[1::2]):
            i = len(parent)
            parent.append(i)
            runs.append((int(x0), int(x1), y))
            current.append(i)
            for j in previous:
                a, b, _ = runs[j]
                if a > x1:
                    break
                if b >= x0:
                    parent[find(i)] = find(j)
        previous = current
    boxes = {}
    for i, (x0, x1, y) in enumerate(runs):
        root = find(i)
        if root not in boxes:
            boxes[root] = [x0, y, x1, y + 1, x1 - x0]
        else:
            b = boxes[root]
            b[0] = min(b[0], x0); b[1] = min(b[1], y)
            b[2] = max(b[2], x1); b[3] = max(b[3], y + 1)
            b[4] += x1 - x0
    return sorted(map(tuple, boxes.values()))


def yolo(box, width, height):
    x0, y0, x1, y1, _ = box
    return ((x0+x1)/(2*width), (y0+y1)/(2*height), (x1-x0)/width, (y1-y0)/height)


def probe(path):
    p = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,nb_frames,avg_frame_rate', '-of', 'json', str(path)], check=True, capture_output=True, text=True)
    return json.loads(p.stdout)['streams'][0]


def frame(path, index):
    p = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(path), '-vf', f'select=eq(n\\,{index})', '-fps_mode', 'passthrough', '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-threads', '1', 'pipe:1'], check=True, capture_output=True)
    return Image.open(io.BytesIO(p.stdout)).convert('RGB')


def main():
    target = OUT / 'sample'
    target.mkdir(exist_ok=False)
    (target / 'previews').mkdir()
    (target / 'candidate_labels').mkdir()
    with (ROOT / 'datasets/curation-v1/dataset_1_video_pairs.csv').open(newline='') as f:
        pairs = list(csv.DictReader(f))
    rows = []
    for split in ('train', 'val', 'test'):
        group = sorted((p for p in pairs if p['split'] == split and p['rgb'] and p['mask']), key=lambda p:p['id'])
        for p in (group[0], group[len(group)//2], group[-1]):
            rp, mp = ROOT / p['rgb'], ROOT / p['mask']
            ri, mi = probe(rp), probe(mp)
            if any(ri.get(k) != mi.get(k) or not ri.get(k) for k in ('width','height','nb_frames','avg_frame_rate')):
                raise ValueError(f'metadata mismatch: {p}')
            index = int(ri['nb_frames']) // 2
            rgb, mask = frame(rp, index), frame(mp, index)
            if rgb.size != mask.size:
                raise ValueError(f'dimension mismatch: {p}')
            w,h = rgb.size
            gray = np.asarray(mask.convert('L'))
            boxes = components(gray, 127)
            stem = f"{split}_{p['id']}_frame{index}"
            with (target/'candidate_labels'/f'{stem}.txt').open('x') as f:
                for b in boxes:
                    f.write('0 ' + ' '.join(f'{v:.8f}' for v in yolo(b,w,h)) + '\n')
            preview = Image.new('RGB',(w*3,h+30),'white')
            preview.paste(rgb,(0,30)); preview.paste(mask,(w,30))
            arr = np.asarray(rgb).copy(); selected = gray > 127
            arr[selected] = (arr[selected].astype(float)*0.55 + np.array([255,0,0])*0.45).astype(np.uint8)
            preview.paste(Image.fromarray(arr),(2*w,30))
            d = ImageDraw.Draw(preview)
            d.text((4,5),'RGB',fill='black'); d.text((w+4,5),'MASK (decoded)',fill='black'); d.text((2*w+4,5),'threshold >127; all components',fill='black')
            for x0,y0,x1,y1,n in boxes:
                d.rectangle((2*w+x0,30+y0,2*w+x1-1,30+y1-1),outline='lime',width=2)
            preview.save(target/'previews'/f'{stem}.jpg',quality=85)
            counts = {str(t): len(components(gray,t)) for t in (63,127,191)}
            rows.append({'split':split,'id':p['id'],'frame':index,'rgb':p['rgb'],'mask':p['mask'],'width':w,'height':h,'components':len(boxes),'foreground_pixels':int(selected.sum()),'component_pixels':[b[4] for b in boxes], 'threshold_component_counts':counts,'status':'UNVERIFIED: instances may merge or fragment; review required'})
            print(stem, 'boxes',len(boxes), 'threshold_counts',counts, flush=True)
    (target/'manifest.json').write_text(json.dumps(rows,indent=2)+'\n')

if __name__ == '__main__': main()
