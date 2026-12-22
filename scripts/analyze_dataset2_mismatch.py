#!/usr/bin/env python3
"""Compare dataset_2 XML and YOLO boxes without changing source annotations."""
import csv
import json
import math
import statistics
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1] / 'data'
DATA = ROOT / 'dataset_2'
OUT = ROOT / 'datasets/curation-v4-dataset2-mismatch'


def iou(a, b):
    iw = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = iw * ih
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - inter
    return inter / union if union > 0 else 0


def assignment(a, b):
    # Hungarian assignment with dummy nodes; maximize total IoU, not input order.
    n = max(len(a), len(b))
    if not n:
        return []
    cost = [[1 - iou(a[i], b[j]) if i < len(a) and j < len(b) else 1
             for j in range(n)] for i in range(n)]
    u, v, p, way = [0.]*(n+1), [0.]*(n+1), [0]*(n+1), [0]*(n+1)
    for i in range(1, n+1):
        p[0] = i
        j0 = 0
        minv, used = [float('inf')]*(n+1), [False]*(n+1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], float('inf'), 0
            for j in range(1, n+1):
                if not used[j]:
                    cur = cost[i0-1][j-1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n+1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    return [(p[j]-1, j-1) for j in range(1, n+1) if p[j] and p[j]-1 < len(a) and j-1 < len(b)]


def describe(values):
    if not values:
        return {}
    s = sorted(values)
    def q(p):
        pos = (len(s)-1)*p
        lo, hi = math.floor(pos), math.ceil(pos)
        return s[lo] + (s[hi]-s[lo])*(pos-lo)
    return {'n':len(s), 'min':s[0], 'p05':q(.05), 'median':q(.5), 'p95':q(.95), 'max':s[-1], 'mean':statistics.fmean(s)}


def write_csv(path, rows, fields):
    with path.open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=False)
    groups = {d: {p.stem:p for p in (DATA/d).iterdir() if p.is_file()} for d in ('IMG','TXT','XML')}
    names = sorted(set().union(*(set(g) for g in groups.values())))
    pairs, images = [], []
    anomalies = []
    for stem in names:
        image_row = {'stem':stem, 'image':str(groups['IMG'].get(stem, '')), 'xml_count':'', 'yolo_count':'', 'matched_count':0, 'unmatched_xml':0, 'unmatched_yolo':0, 'dimension_mismatch':'', 'status':'ok'}
        try:
            if any(stem not in groups[d] for d in groups):
                raise ValueError('missing one or more image/XML/TXT files')
            with Image.open(groups['IMG'][stem]) as im:
                w, h = im.size
            root = ET.parse(groups['XML'][stem]).getroot()
            xw, xh = int(root.findtext('size/width')), int(root.findtext('size/height'))
            image_row['dimension_mismatch'] = (w,h) != (xw,xh)
            xml_boxes, classes = [], []
            for obj in root.findall('object'):
                box = obj.find('bndbox')
                xml_boxes.append(tuple(float(box.findtext(k)) for k in ('xmin','ymin','xmax','ymax')))
                classes.append(obj.findtext('name', ''))
            yolo_boxes, ids = [], []
            for line in groups['TXT'][stem].read_text(encoding='utf-8').splitlines():
                if not line.strip():
                    continue
                parts = line.split()
                if len(parts) != 5:
                    raise ValueError('YOLO row must have 5 fields')
                ids.append(parts[0])
                cx, cy, bw, bh = map(float, parts[1:])
                yolo_boxes.append(((cx-bw/2)*w, (cy-bh/2)*h, (cx+bw/2)*w, (cy+bh/2)*h))
            for box in xml_boxes+yolo_boxes:
                if not all(math.isfinite(x) for x in box) or box[2] <= box[0] or box[3] <= box[1]:
                    raise ValueError('nonfinite or nonpositive box')
            matches = assignment(xml_boxes, yolo_boxes)
            image_row.update(xml_count=len(xml_boxes), yolo_count=len(yolo_boxes), matched_count=len(matches), unmatched_xml=len(xml_boxes)-len(matches), unmatched_yolo=len(yolo_boxes)-len(matches))
            for i,j in matches:
                a,b = xml_boxes[i], yolo_boxes[j]
                delta = [b[k]-a[k] for k in range(4)]
                maxdiff = max(map(abs, delta))
                score = iou(a,b)
                category = 'rounding_or_equal' if maxdiff <= .01 else 'small' if maxdiff <= 2 else 'substantial'
                row = {'stem':stem, 'xml_index_1based':i+1, 'yolo_index_1based':j+1, 'xml_class':classes[i], 'yolo_class':ids[j], 'image_width':w, 'image_height':h, 'xml_width':xw, 'xml_height':xh, 'iou':score, 'max_abs_edge_delta_px':maxdiff, 'category':category}
                for k, name in enumerate(('xmin','ymin','xmax','ymax')):
                    row['xml_'+name] = a[k]
                    row['yolo_'+name] = b[k]
                    row['delta_'+name] = delta[k]
                row['delta_center_x'] = (delta[0]+delta[2])/2
                row['delta_center_y'] = (delta[1]+delta[3])/2
                row['delta_width'] = delta[2]-delta[0]
                row['delta_height'] = delta[3]-delta[1]
                pairs.append(row)
        except Exception as exc:
            image_row['status'] = 'error: '+str(exc)
            anomalies.append({'stem':stem, 'error':str(exc)})
        images.append(image_row)
    pair_fields = ['stem','xml_index_1based','yolo_index_1based','xml_class','yolo_class','image_width','image_height','xml_width','xml_height','iou','max_abs_edge_delta_px','category'] + [prefix+k for k in ('xmin','ymin','xmax','ymax') for prefix in ('xml_','yolo_','delta_')] + ['delta_center_x','delta_center_y','delta_width','delta_height']
    write_csv(OUT/'box_comparisons.csv', pairs, pair_fields)
    write_csv(OUT/'image_inventory.csv', images, list(images[0]) if images else ['stem'])
    exact = [p for p in pairs if p['category'] == 'rounding_or_equal']
    small = [p for p in pairs if p['category'] == 'small']
    substantial = [p for p in pairs if p['category'] == 'substantial']
    summary = {'method':'XML coordinates treated as continuous edges, without 1-based correction; YOLO normalized coordinates converted using actual image dimensions. Maximum-total-IoU one-to-one assignment per image; no class filtering or IoU threshold, so zero-IoU matches remain unresolved. Delta = YOLO minus XML.', 'categories':'rounding_or_equal: max absolute edge delta <= 0.01 px; small: >0.01 and <=2 px; substantial: >2 px. These are descriptive thresholds, not correctness judgments.', 'input_file_counts':{d:len(g) for d,g in groups.items()}, 'unique_stems':len(names), 'images_successful':sum(r['status']=='ok' for r in images), 'errors':anomalies, 'dimension_mismatch_images':sum(r['dimension_mismatch'] is True for r in images), 'xml_boxes':sum(r['xml_count'] for r in images if r['xml_count'] != ''), 'yolo_boxes':sum(r['yolo_count'] for r in images if r['yolo_count'] != ''), 'matched_boxes':len(pairs), 'unmatched_xml':sum(r['unmatched_xml'] for r in images), 'unmatched_yolo':sum(r['unmatched_yolo'] for r in images), 'categories_count':dict(Counter(p['category'] for p in pairs)), 'images_with_substantial':len({p['stem'] for p in substantial}), 'iou':describe([p['iou'] for p in pairs]), 'iou_below_0_9':sum(p['iou'] < .9 for p in pairs), 'iou_below_0_5':sum(p['iou'] < .5 for p in pairs), 'edge_deltas_all':{k:describe([p['delta_'+k] for p in pairs]) for k in ('xmin','ymin','xmax','ymax')}, 'edge_deltas_substantial':{k:describe([p['delta_'+k] for p in substantial]) for k in ('xmin','ymin','xmax','ymax')}, 'box_shape_deltas_all':{k:describe([p['delta_'+k] for p in pairs]) for k in ('center_x','center_y','width','height')}, 'xml_classes':dict(Counter(p['xml_class'] for p in pairs)), 'yolo_classes':dict(Counter(p['yolo_class'] for p in pairs))}
    with (OUT/'summary.json').open('x', encoding='utf-8') as f:
        json.dump(summary, f, indent=2, allow_nan=False)
        f.write('\n')
    print(json.dumps(summary, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
