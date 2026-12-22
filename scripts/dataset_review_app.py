import csv
import io
import json
import mimetypes
import math
import os
import threading
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parents[1] / "data"
D1 = ROOT / "datasets" / "dataset1-review-handoff-20261117"
D2 = ROOT / "datasets" / "curation-v7-dataset2-human-review"
D3 = ROOT / "dataset_3"
ARCHIVE = ROOT / "datasets" / "_archive"
STORE_PATH = Path(__file__).with_name("approval_review.json")
VALID_DECISIONS = {"approve", "revise", "reject", "uncertain"}


def _items_d1():
    items = []
    with (D1 / "decisions.csv").open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            image = ARCHIVE / "curation-v3-mask-review-samples" / "previews" / f"{row['split']}_{row['id']}_frame{int(row['frame']):04d}.jpg"
            if image.is_file():
                items.append({"dataset": "d1", "id": f"{row['split']}_{row['id']}", "split": row["split"], "image": image.relative_to(ROOT).as_posix(), "label": f"Frame {row['frame']}", "details": {"question": "Periksa alignment temporal dan boundary/class. Sampel terpilih ini bukan representasi seluruh dataset."}})
    return items


def _d2_boxes(row):
    boxes = []
    for comparison in row.get("comparisons", []):
        try:
            width, height = int(float(comparison["image_width"])), int(float(comparison["image_height"]))
            def box(prefix, cls):
                x1, y1 = float(comparison[f"{prefix}_xmin"]), float(comparison[f"{prefix}_ymin"])
                x2, y2 = float(comparison[f"{prefix}_xmax"]), float(comparison[f"{prefix}_ymax"])
                if width <= 0 or height <= 0 or x2 <= x1 or y2 <= y1:
                    return None
                return {"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1, "class": str(cls)}
            xml_box = box("xml", comparison.get("xml_class", "?"))
            yolo_box = box("yolo", comparison.get("yolo_class", "?"))
            if xml_box or yolo_box:
                boxes.append({"width": width, "height": height, "xml": xml_box, "yolo": yolo_box})
        except (KeyError, TypeError, ValueError):
            continue
    return boxes


def _items_d2():
    data = json.loads((D2 / "records.json").read_text(encoding="utf-8"))
    items = []
    for row in data:
        rel = Path(row["image"])
        if not rel.is_absolute() and (ROOT / rel).is_file():
            details = {k: row.get(k, "") for k in ("priority_name", "original_status", "original_reasons", "min_iou", "unmatched_xml", "unmatched_yolo", "dimension_mismatch", "duplicate_peers", "yolo_original", "xml_original", "comparisons")}
            details["boxes"] = _d2_boxes(row)
            details["image_width"] = int(float(row["comparisons"][0]["image_width"])) if row.get("comparisons") else None
            details["image_height"] = int(float(row["comparisons"][0]["image_height"])) if row.get("comparisons") else None
            items.append({"dataset": "d2", "id": rel.stem, "split": "queue", "image": rel.as_posix(), "label": f"Priority {row.get('priority', '?')} · {rel.name}", "details": details})
    return items


def _parse_d3_label(path):
    if not path.is_file():
        return {"label_status": "missing", "boxes": [], "invalid_lines": [], "raw_label": ""}
    content = path.read_text(encoding="utf-8", errors="replace")
    boxes, invalid = [], []
    for number, line in enumerate(content.splitlines(), 1):
        if not line.strip():
            continue
        try:
            parts = line.split()
            if len(parts) != 5 or not parts[0].isdigit():
                raise ValueError
            x, y, width, height = map(float, parts[1:])
            if not all(math.isfinite(v) for v in (x, y, width, height)) or width <= 0 or height <= 0:
                raise ValueError
            left, top = x - width / 2, y - height / 2
            if left < -1e-9 or top < -1e-9 or x + width / 2 > 1 + 1e-9 or y + height / 2 > 1 + 1e-9:
                raise ValueError
            boxes.append({"x": left, "y": top, "width": width, "height": height, "class": parts[0]})
        except ValueError:
            invalid.append(number)
    status = "malformed" if invalid else "valid" if boxes else "empty"
    return {"label_status": status, "boxes": boxes, "invalid_lines": invalid, "raw_label": content.strip()}


def _items_d3():
    items = []
    for split in ("train", "valid", "test"):
        images, labels = D3 / split / "images", D3 / split / "labels"
        for image in sorted(images.iterdir() if images.is_dir() else []):
            if image.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                continue
            details = _parse_d3_label(labels / (image.stem + ".txt"))
            details["question"] = "Tinjau citra asli dan label sumber; label kosong bukan bukti negatif dan format benar bukan bukti akurasi."
            items.append({"dataset": "d3", "id": f"{split}-{image.stem}", "split": split, "image": image.relative_to(ROOT).as_posix(), "label": f"{split} · {image.name}", "details": details})
    return items


class ReviewStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.data = {"reviews": {}}
        if self.path.is_file():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, dataset, item_id):
        with self.lock:
            return dict(self.data["reviews"].get(f"{dataset}:{item_id}", {}))

    def save(self, dataset, item_id, review):
        with self.lock:
            current = dict(self.data["reviews"].get(f"{dataset}:{item_id}", {}))
            current.update(review)
            current["updated_at"] = datetime.now(timezone.utc).isoformat()
            self.data["reviews"][f"{dataset}:{item_id}"] = current
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.path)
            return current


def make_server(host="127.0.0.1", port=8765, root=ROOT, items=None, store=None):
    root = Path(root).resolve()
    items = list(items if items is not None else _items_d1() + _items_d2() + _items_d3())
    store = store or ReviewStore(STORE_PATH)
    by_key = {(item["dataset"], item["id"]): item for item in items}
    groups = {key: [x for x in items if x["dataset"] == key] for key in ("d1", "d2", "d3")}
    labels = {"d1": "Dataset 1 · mask/frame", "d2": "Dataset 2 · annotation conflicts", "d3": "Dataset 3 · YOLO labels"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass
        def _send(self, status, body, content_type="application/json; charset=utf-8"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status); self.send_header("Content-Type", content_type); self.send_header("Content-Length", str(len(data))); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(data)
        def _json(self, status, payload):
            return self._send(status, json.dumps(payload, ensure_ascii=False))
        def do_GET(self):
            parsed = urlparse(self.path); path = unquote(parsed.path)
            if path == "/": return self._send(200, PAGE, "text/html; charset=utf-8")
            if path == "/api/status":
                result = {"datasets": {}}
                for ds, rows in groups.items():
                    counts = Counter(store.get(ds, item["id"]).get("decision") or "pending" for item in rows)
                    result["datasets"][ds] = {"label": labels[ds], "total": len(rows), "approved": counts["approve"], "revise": counts["revise"], "rejected": counts["reject"], "uncertain": counts["uncertain"], "pending": counts["pending"]}
                return self._json(200, result)
            if path == "/api/items":
                ds = parse_qs(parsed.query).get("dataset", [""])[0]
                if ds not in groups: return self._json(400, {"error": "dataset must be d1, d2, or d3"})
                return self._json(200, {"items": [{**item, "review": store.get(ds, item["id"])} for item in groups[ds]]})
            if path.startswith("/api/image/"):
                parts = path.split("/")
                if len(parts) != 5: return self._json(404, {"error": "not found"})
                item = by_key.get((parts[3], parts[4]))
                if not item: return self._json(404, {"error": "not found"})
                file_path = (root / item["image"]).resolve()
                if root not in file_path.parents or not file_path.is_file(): return self._json(404, {"error": "image unavailable"})
                return self._send(200, file_path.read_bytes(), mimetypes.guess_type(file_path.name)[0] or "application/octet-stream")
            if path.startswith("/api/file/d1/"):
                file_path = (root / Path(path.removeprefix("/api/file/d1/").lstrip("/"))).resolve()
                allowed = (ARCHIVE / "curation-v3-mask-review-samples" / "previews").resolve()
                if allowed not in file_path.parents or file_path.suffix.lower() not in {".jpg", ".jpeg", ".png"} or not file_path.is_file(): return self._json(404, {"error": "not found"})
                return self._send(200, file_path.read_bytes(), mimetypes.guess_type(file_path.name)[0] or "image/jpeg")
            if path == "/api/export.csv":
                output = io.StringIO(newline=""); fields = ["dataset", "item_id", "split", "image", "decision", "reviewer", "notes", "updated_at"]; writer = csv.DictWriter(output, fieldnames=fields); writer.writeheader()
                for item in items:
                    review = store.get(item["dataset"], item["id"])
                    if review: writer.writerow({"dataset": item["dataset"], "item_id": item["id"], "split": item.get("split", ""), "image": item["image"], **review})
                return self._send(200, output.getvalue(), "text/csv; charset=utf-8")
            return self._json(404, {"error": "not found"})
        def do_POST(self):
            if self.path != "/api/review": return self._json(404, {"error": "not found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size < 1 or size > 12000: return self._json(413, {"error": "invalid request size"})
                payload = json.loads(self.rfile.read(size)); ds, item_id, decision = payload.get("dataset"), payload.get("item_id"), payload.get("decision")
                if (ds, item_id) not in by_key: return self._json(404, {"error": "unknown item"})
                if decision not in VALID_DECISIONS: return self._json(400, {"error": "decision must be approve, revise, reject, or uncertain"})
                review = store.save(ds, item_id, {"decision": decision, "reviewer": str(payload.get("reviewer", "")).strip()[:120], "notes": str(payload.get("notes", "")).strip()[:4000]})
                return self._json(200, {"ok": True, "review": review})
            except (ValueError, TypeError, json.JSONDecodeError): return self._json(400, {"error": "invalid JSON request"})

    return ThreadingHTTPServer((host, port), Handler)


PAGE = r'''<!doctype html><html lang="id"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Dataset Review</title><style>
:root{font:14px system-ui,sans-serif;color:#192e23;background:#edf0ed}
*{box-sizing:border-box}
body{margin:0}
button,input,textarea{font:inherit}
button{cursor:pointer;background:white;color:inherit;border:1px solid #aab7ad;border-radius:5px;padding:7px 10px;min-height:36px}
button:disabled{opacity:.45;cursor:not-allowed}
button:focus-visible,input:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid #185d9a;outline-offset:2px}
header{height:36px;padding:7px 12px;background:#143a28;color:white}
h1{font-size:16px;margin:0}
.wrap{padding:0 8px 16px}
.workstation{height:calc(100dvh - 36px);padding:8px 0;display:grid;grid-template-columns:minmax(0,1fr);grid-template-rows:auto auto minmax(0,1fr);gap:8px}
#review-queue{padding:18px;margin-top:8px;background:white;border:1px solid #d4dcd5;border-radius:6px}
.dataset-sidebar{display:flex;align-items:center;gap:12px;min-width:0}
.tabs{display:flex;gap:6px;flex:1}
.tabs button[aria-current=true],.box-toggle .active,.filter-chips button[aria-pressed=true],.grid-pagination button[aria-current=page]{background:#2b5945;color:white;border-color:#2b5945}
.context-details{position:relative}
.context-details>summary{cursor:pointer;padding:8px}
.context-details[open]>.summary,.context-details[open]>.shortcut-guide{position:absolute;right:0;top:36px;z-index:5;background:white;border:1px solid #aab7ad;padding:16px;width:300px;box-shadow:0 4px 16px #0002}
.stat h2{font-size:14px;margin:0 0 8px}
.stat p{margin:6px 0}
.counts{padding:0;list-style:none}
.counts li{display:flex;justify-content:space-between}
.progress-track{height:6px;background:#e0e6df}
.progress-fill{height:100%;background:#24864c}
.shortcut-guide{font-size:13px;line-height:1.5}
.toolbar{display:flex;align-items:center;gap:8px}
.toolbar label{display:flex;align-items:center;gap:6px}
.toolbar input{width:85px;padding:7px}
.toolbar>div{display:flex;gap:6px;margin-left:auto}
#position{font-variant-numeric:tabular-nums;font-weight:600}
#jump-error,#grid-jump-error{color:#9b2621}
#content{min-height:0}
.body{display:grid;grid-template-columns:minmax(0,1fr) 290px;gap:8px;height:100%;min-height:0}
.panel{background:white;border:1px solid #d4dcd5;border-radius:6px;min-width:0;min-height:0;overflow:hidden}
.viewer{display:flex;flex-direction:column}
.canvas{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;background:#202824;padding:8px;overflow:hidden}
.image-wrap{position:relative;line-height:0;flex:none}
.image-wrap img{display:block;width:100%;height:100%;object-fit:contain}
.image-wrap svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.box-toggle{display:flex;gap:5px;padding:6px 8px;flex-wrap:wrap}
.legend{font-size:12px;padding:0 8px 6px}
.legend span{margin-right:10px}
.xml-key{color:#16803c}
.yolo-key{color:#c43327}
.meta{display:flex;flex-direction:column;padding:12px;overflow:auto}
.meta h2{font-size:15px;margin:0 0 8px;overflow-wrap:anywhere}
.meta p{margin:8px 0}
.meta label{display:block;font-weight:600}
.meta input,.meta textarea{display:block;width:100%;font-weight:400;padding:8px;border:1px solid #aab7ad;border-radius:4px;margin:5px 0 10px}
.meta textarea{min-height:80px;resize:vertical}
.muted,.decision-help{font-size:12px;line-height:1.5;color:#455a4b}
.meta details{font-size:13px;border-bottom:1px solid #d4dcd5;padding-bottom:8px;margin-bottom:6px}
.meta summary{cursor:pointer;font-weight:600}
pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:200px;overflow:auto;background:#edf0ed;padding:8px}
.actions{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:auto;padding-top:10px;position:sticky;bottom:-12px;background:white}
.actions button{background:#2b5945;color:white;border:0;min-height:44px}
.actions button[data-decision=revise]{background:#805000}
.actions button[data-decision=reject]{background:#a33a32}
.actions button[data-decision=uncertain]{background:#586571}
.queue-header{display:flex;align-items:center;justify-content:space-between;gap:12px}
.status-heading{margin:0;font-size:18px}
.status-help{font-size:13px;color:#455a4b;line-height:1.5}
.grid-controls{display:flex;flex-direction:column;gap:14px;margin:12px 0}
.filter-group>span{display:block;font-weight:600;margin-bottom:6px}
.filter-chips,.grid-pagination{display:flex;flex-wrap:wrap;gap:5px}
.grid-page-info{font-size:13px;margin-bottom:8px}
.grid-page-info span{margin-right:12px}
.grid-pagination-wrap label{display:flex;align-items:center;gap:6px;margin-top:10px}
.grid-pagination-wrap input{width:80px;padding:8px}
.status-grid{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:6px;padding:4px}
.status-grid button{min-height:40px}
.status-grid button[aria-current=true]{outline:3px solid #174f39;outline-offset:1px}
.approve{background:#d9efdf}
.revise{background:#fff0cc}
.reject{background:#f9dcd9}
.uncertain{background:#e0e6eb}
.grid-empty{grid-column:1/-1}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap}

@media(max-width:900px){.workstation{height:auto;min-height:calc(100dvh - 36px)}
.dataset-sidebar{flex-wrap:wrap;gap:4px}
.tabs{flex-basis:100%;flex-wrap:wrap}
.tabs button{flex:1}
.toolbar{flex-wrap:wrap}
.toolbar>div{margin-left:0}
.body{display:flex;flex-direction:column;height:auto}
.canvas{height:65dvh;flex:none;min-height:280px}
.meta{overflow:visible}
.actions{position:static}
.status-grid{grid-template-columns:repeat(5,minmax(0,1fr))}
.context-details[open]>.summary,.context-details[open]>.shortcut-guide{position:static;width:min(300px,85vw)}
header h1{font-size:14px}
.toolbar #jump-error{width:100%}
}

</style><header><h1>Dataset Review <span style="font-weight:400;opacity:.8">· Pemeriksaan anotasi</span></h1></header><main class="wrap"><div class="workstation"><aside class="dataset-sidebar" aria-label="Dataset dan progres"><nav id="tabs" class="tabs" aria-label="Pilih dataset"></nav><details class="context-details"><summary>Progres dataset</summary><section id="summary" class="summary" aria-label="Progres dataset terpilih"></section></details><details class="context-details"><summary>Pintasan keyboard</summary><section class="stat shortcut-guide" aria-label="Pintasan keyboard"><h2>Pintasan keyboard</h2><p>S / ←: item sebelumnya<br>D / →: item berikutnya<br>A: approve<br>R: fokus catatan<br>U: uncertain<br>?: bantuan</p><p><b>Khusus Dataset 2</b><br>X: XML benar<br>Y: YOLO benar<br>1: tampilkan YOLO<br>3: tampilkan XML<br>5: tampilkan keduanya</p><p>A dan U langsung menyimpan keputusan. X dan Y menambah catatan lalu menyimpan sebagai revise. Pintasan tidak aktif saat mengetik di kolom atau memilih filter.</p></section></details></aside><div class="toolbar"><span id="position" role="status"></span><label>Nomor item <input id="jump-number" type="number" min="1" step="1" aria-describedby="jump-error"></label><button id="jump-go">Pergi</button><span id="jump-error" role="status"></span><div><button id="prev">← Sebelumnya</button> <button id="next">Berikutnya →</button></div></div><section id="content"></section></div><section id="review-queue" aria-labelledby="queue-title"><div class="queue-header"><h2 id="queue-title" class="status-heading">Daftar item</h2></div><p class="status-help">Pilih nomor untuk membuka item. Filter hanya mengubah daftar ini, bukan navigasi sebelumnya/berikutnya.</p><div class="grid-controls"><div class="filter-group" role="group" aria-label="Filter status"><span>Filter status</span><div id="grid-filter" class="filter-chips"></div></div><div class="grid-pagination-wrap"><div id="grid-page" class="grid-page-info" role="status" aria-atomic="true"></div><nav class="grid-pagination" aria-label="Navigasi halaman status"><button id="grid-prev" aria-label="Halaman daftar sebelumnya">← Sebelumnya</button><span id="grid-pages" class="grid-pagination"></span><button id="grid-next" aria-label="Halaman daftar berikutnya">Berikutnya →</button></nav><label>Ke halaman <input id="grid-page-jump" type="number" min="1" step="1" aria-describedby="grid-page grid-jump-error"><button id="grid-page-go">Pergi</button></label><span id="grid-jump-error" role="status"></span></div></div><div id="status-grid" class="status-grid"></div></section></main><script>
const names={d1:"Dataset 1 · mask/frame",d2:"Dataset 2 · konflik anotasi",d3:"Dataset 3 · YOLO labels"};let dataset="d1",items=[],index=0,boxMode="both",gridOffset=0,gridFilter="all",loadVersion=0;const drafts=new Map();const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));async function get(p){let r=await fetch(p);if(!r.ok)throw Error("HTTP "+r.status);return r.json()}
async function refreshSummary(){let d=await get("/api/status"),v=d.datasets[dataset];if(!v)return;const reviewed=v.total-v.pending,percent=v.total?Math.round(reviewed/v.total*100):0;document.querySelector("#summary").innerHTML=`<div class="stat"><h2>Progres ${esc(names[dataset])}</h2><p><b>${reviewed} / ${v.total}</b> ditinjau · ${percent}%</p><div class="progress-track" role="progressbar" aria-label="Item ditinjau" aria-valuemin="0" aria-valuemax="${v.total}" aria-valuenow="${reviewed}"><div class="progress-fill" style="width:${percent}%"></div></div><ul class="counts"><li>Approve <b>${v.approved}</b></li><li>Revise <b>${v.revise}</b></li><li>Reject <b>${v.rejected}</b></li><li>Uncertain <b>${v.uncertain}</b></li><li>Pending <b>${v.pending}</b></li></ul></div>`}
function renderTabs(){document.querySelector("#tabs").innerHTML=Object.entries(names).map(([k,v])=>`<button type="button" data-dataset="${k}" ${k===dataset?'aria-current="true"':''}>${esc(v)}</button>`).join("");document.querySelectorAll("#tabs button").forEach(b=>b.onclick=()=>{if(b.dataset.dataset!==dataset)load(b.dataset.dataset)})}
const QUEUE_SIZE=32;
function syncQueuePage(){const indices=items.map((_,i)=>i).filter(i=>gridFilter==="all"||(items[i].review?.decision||"pending")===gridFilter);const selected=indices.indexOf(index);gridOffset=selected<0?0:Math.floor(selected/QUEUE_SIZE)}
function navigateTo(next){if(saving||!items.length)return;rememberDraft();index=Math.max(0,Math.min(items.length-1,next));syncQueuePage();draw()}
function fitImage(){const image=document.querySelector("#review-image"),canvas=document.querySelector(".canvas");if(!image?.naturalWidth||!canvas)return;const width=canvas.clientWidth-16,height=canvas.clientHeight-16,scale=Math.min(width/image.naturalWidth,height/image.naturalHeight);const wrap=image.parentElement;wrap.style.width=image.naturalWidth*scale+"px";wrap.style.height=image.naturalHeight*scale+"px"}
const imageObserver=new ResizeObserver(fitImage);
async function load(ds){if(saving)return;rememberDraft();const version=++loadVersion;const result=await get("/api/items?dataset="+ds);if(version!==loadVersion)return;rememberDraft();dataset=ds;index=0;gridOffset=0;items=result.items;renderTabs();draw();renderGrid();await refreshSummary()}
window.addEventListener("beforeunload",e=>{if(drafts.size){e.preventDefault();e.returnValue=""}});
function reviewerName(){try{return localStorage.getItem("reviewer-name")||""}catch(e){return ""}}
function rememberDraft(){const item=items[index],reviewer=document.querySelector("#reviewer"),notes=document.querySelector("#notes");if(item&&reviewer&&notes)drafts.set(dataset+":"+item.id,{reviewer:reviewer.value,notes:notes.value})}
function gridPage(rows,filter,page,size){const indices=rows.map((item,i)=>({i,status:item.review?.decision||"pending"})).filter(x=>filter==="all"||x.status===filter).map(x=>x.i),pages=Math.max(1,Math.ceil(indices.length/size));page=Math.max(0,Math.min(page,pages-1));return {indices:indices.slice(page*size,(page+1)*size),page,pages,total:indices.length}}
function jumpIndex(value,total){if(!/^[0-9]+$/.test(value))return null;const n=Number(value);return Number.isSafeInteger(n)&&n>=1&&n<=total?n-1:null}
function pageNumbers(page,pages){const visible=new Set([1,pages]);for(let n=Math.max(1,page);n<=Math.min(pages,page+2);n++)visible.add(n);const sorted=[...visible].sort((a,b)=>a-b),result=[];for(const n of sorted){if(result.length){const previous=result[result.length-1];if(n-previous===2)result.push(previous+1);else if(n-previous>2)result.push(null)}result.push(n)}return result}
function renderFilters(){const labels={all:"Semua",pending:"Pending",approve:"Approve",revise:"Revise",reject:"Reject",uncertain:"Uncertain"};const el=document.querySelector("#grid-filter");el.innerHTML=Object.entries(labels).map(([key,label])=>`<button type="button" data-filter="${key}" aria-pressed="${key===gridFilter}">${label}</button>`).join("");el.querySelectorAll("button").forEach(b=>b.onclick=()=>{gridFilter=b.dataset.filter;gridOffset=0;renderGrid();document.querySelector(`#grid-filter button[data-filter="${gridFilter}"]`)?.focus()})}
function renderGrid(){const filter=gridFilter,g=gridPage(items,filter,gridOffset,QUEUE_SIZE);renderFilters();gridOffset=g.page;document.querySelector("#grid-page-jump").value=g.page+1;document.querySelector("#grid-page-jump").max=g.pages;document.querySelector("#grid-page-jump").disabled=!g.total;document.querySelector("#grid-page-go").disabled=!g.total;document.querySelector("#grid-page-jump").removeAttribute("aria-invalid");document.querySelector("#grid-jump-error").textContent="";document.querySelector("#grid-page").innerHTML=`<span class="grid-range">${g.total?g.page*QUEUE_SIZE+1:0}–${Math.min((g.page+1)*QUEUE_SIZE,g.total)} dari ${g.total} item</span><span class="grid-page-number">Halaman ${g.page+1} / ${g.pages}</span>`;const pages=document.querySelector("#grid-pages");pages.innerHTML=pageNumbers(g.page,g.pages).map(n=>n===null?'<span class="page-ellipsis" aria-hidden="true">…</span>':`<button type="button" data-page="${n-1}" aria-label="Halaman ${n}" ${n===g.page+1?'aria-current="page"':''}>${n}</button>`).join("");pages.querySelectorAll("button").forEach(b=>b.onclick=()=>{gridOffset=Number(b.dataset.page);renderGrid();document.querySelector(`#grid-pages button[data-page="${gridOffset}"]`)?.focus()});document.querySelector("#grid-prev").disabled=g.page===0;document.querySelector("#grid-next").disabled=g.page>=g.pages-1;const el=document.querySelector("#status-grid");el.innerHTML=g.indices.map(i=>{const status=items[i].review?.decision||"pending";return `<button class="queue-chip ${esc(status)}" data-index="${i}" aria-current="${i===index}" aria-label="Item ${i+1}: ${esc(status)}">${i+1}<span class="sr-only"> ${esc(status)}</span></button>`}).join("")||'<p class="grid-empty">Tidak ada item dengan status ini.</p>';el.querySelectorAll("button").forEach(b=>b.onclick=()=>{if(!saving){navigateTo(Number(b.dataset.index));document.querySelector("#jump-number").focus({preventScroll:true});document.querySelector(".workstation").scrollIntoView({block:"start"})}})}
function boxRect(b,color,label){if(!b)return "";return `<rect x="${b.x}" y="${b.y}" width="${b.width}" height="${b.height}" fill="none" stroke="${color}" stroke-width="3" vector-effect="non-scaling-stroke"/><text x="${b.x+3}" y="${Math.max(14,b.y-4)}" fill="${color}" stroke="white" stroke-width="3" paint-order="stroke" font-size="13" font-weight="700">${esc(label)} · ${esc(b.class)}</text>`}
function overlay(details){if(!details.boxes?.length)return "";const b=details.boxes[0],showXml=boxMode!=="yolo",showYolo=boxMode!=="xml";const shapes=details.boxes.map((pair,i)=>(showXml?boxRect(pair.xml,"#16a34a",`XML ${i+1}`):"")+(showYolo?boxRect(pair.yolo,"#dc2626",`YOLO ${i+1}`):"")).join("");return `<svg id="overlay" viewBox="0 0 ${b.width} ${b.height}" preserveAspectRatio="none" aria-label="Overlay kotak anotasi">${shapes}</svg>`}
function d3Overlay(details){if(!details.boxes?.length)return "";return `<svg id="overlay" viewBox="0 0 1 1" preserveAspectRatio="none" aria-label="Overlay kotak YOLO">${details.boxes.map((b,i)=>`<rect x="${b.x}" y="${b.y}" width="${b.width}" height="${b.height}" fill="none" stroke="#dc2626" stroke-width="3" vector-effect="non-scaling-stroke"><title>YOLO ${i+1} · class ${esc(b.class)}</title></rect>`).join("")}</svg>`}
function d3Status(d){const count=d.boxes?.length||0;const state={valid:"Label terbaca",empty:"Label kosong — bukan bukti negatif",missing:"File label tidak ditemukan",malformed:`Label bermasalah pada baris ${(d.invalid_lines||[]).join(", ")}`}[d.label_status]||"Status label tidak diketahui";return `<p role="status"><b>${esc(state)}</b> · ${count} kotak valid ditampilkan</p>`}
function draw(){const target=document.querySelector("#content");if(!items.length){target.innerHTML="Tidak ada item";return}index=Math.max(0,Math.min(index,items.length-1));const item=items[index],d=item.details||{},r={...(item.review||{}),...(drafts.get(dataset+":"+item.id)||{})};document.querySelector("#jump-number").value=index+1;document.querySelector("#jump-number").max=items.length;document.querySelector("#position").textContent=`Item ${index+1} / ${items.length}`;document.querySelector("#prev").disabled=index===0;document.querySelector("#next").disabled=index===items.length-1;renderGrid();let controls="",summary="";if(dataset==="d2"){controls=`<div class="box-toggle"><button data-mode="both" class="${boxMode==='both'?'active':''}">YOLO + XML</button><button data-mode="yolo" class="${boxMode==='yolo'?'active':''}">YOLO saja</button><button data-mode="xml" class="${boxMode==='xml'?'active':''}">XML saja</button></div><div class="legend"><span class="xml-key">■ XML</span><span class="yolo-key">■ YOLO</span> Overlay di-scale sesuai dimensi anotasi.</div>`;summary=`<p class="muted"><b>${esc(d.priority_name)}</b> · IoU ${esc(d.min_iou)} · peers ${esc(d.duplicate_peers)}</p><p class="muted">Kotak merah = YOLO (class ${esc(d.boxes?.[0]?.yolo?.class)}); hijau = XML (${esc(d.boxes?.[0]?.xml?.class)}). IoU tinggi berarti kotaknya serupa, bukan bukti bahwa lokasinya benar. Tinjau gambar, lalu tentukan keputusan.</p><details><summary>Anotasi sumber mentah</summary><h3>YOLO</h3><pre>${esc(d.yolo_original)}</pre><h3>XML</h3><pre>${esc(d.xml_original)}</pre></details>`}else if(dataset==="d3")summary=`<p class="muted">${esc(d.question||"")}</p><pre>${esc(d.raw_label||"")}</pre>`;else summary=`<p class="muted">${esc(d.question||"")}</p>`;target.innerHTML=`<div class="body"><section class="panel viewer"><div class="canvas"><div class="image-wrap"><img id="review-image" src="/api/image/${dataset}/${encodeURIComponent(item.id)}" alt="${esc(item.label)}">${dataset==='d2'?overlay(d):dataset==='d3'?d3Overlay(d):""}</div></div>${controls}</section><section class="panel meta"><h2>${esc(item.label)} · ${index+1}/${items.length}</h2>${dataset==='d3'?d3Status(d):""}<details><summary>Detail & anotasi sumber</summary>${summary}</details><p>Status tersimpan: <b>${esc(r.decision||"Belum diputuskan")}</b></p><label>Reviewer<input id="reviewer" value="${esc(r.reviewer??reviewerName())}"></label><label>Catatan<textarea id="notes">${esc(r.notes||"")}</textarea></label><p class="decision-help">Pilih keputusan untuk menyimpan reviewer dan catatan. Keputusan dapat diubah kemudian. Otomatis lanjut setelah tersimpan.</p><div class="actions" aria-label="Simpan keputusan">${[["approve","Approve — setujui"],["revise","Revise — perlu perbaikan"],["reject","Reject — tolak"],["uncertain","Uncertain — ragu"]].map(([v,t])=>`<button data-decision="${v}">${t}</button>`).join("")}</div></section></div>`;document.querySelector("#reviewer").oninput=()=>{try{localStorage.setItem("reviewer-name",document.querySelector("#reviewer").value)}catch(e){}rememberDraft()};document.querySelector("#notes").oninput=rememberDraft;document.querySelectorAll(".box-toggle button").forEach(b=>b.onclick=()=>{boxMode=b.dataset.mode;draw()});document.querySelectorAll(".actions button").forEach(b=>b.onclick=async()=>{if(saving)return;saving=true;try{await save(item,b.dataset.decision)}catch(err){alert("Gagal menyimpan: "+err.message)}finally{saving=false}});imageObserver.disconnect();imageObserver.observe(document.querySelector(".canvas"));document.querySelector("#review-image").onload=fitImage;fitImage()}
async function save(item,decision){let payload={dataset,item_id:item.id,decision,reviewer:document.querySelector("#reviewer").value,notes:document.querySelector("#notes").value};let res=await fetch("/api/review",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});if(!res.ok)throw Error("Gagal menyimpan");const saved=await res.json();item.review=saved.review;drafts.delete(dataset+":"+item.id);renderGrid();await refreshSummary();if(index<items.length-1){index+=1;syncQueuePage();draw()}else{draw();document.querySelector("#content .meta").insertAdjacentHTML("afterbegin","<p role='status' class='muted'>Review selesai untuk dataset ini.</p>")}}
let saving=false;
function shortcutAction(key){return ({a:'approve',r:'edit',x:'xml-correct',y:'yolo-correct',u:'uncertain','1':'yolo','3':'xml','5':'both',ArrowLeft:'prev',ArrowRight:'next',s:'prev',d:'next','?':'help'})[key]||null}
function installShortcuts(){document.addEventListener('keydown',async e=>{if(e.target.closest('#review-queue')||e.repeat||e.ctrlKey||e.metaKey||e.altKey||saving||!items.length)return;const target=e.target;if(target.isContentEditable||['INPUT','TEXTAREA','SELECT'].includes(target.tagName))return;const action=shortcutAction(e.key.length===1?e.key.toLowerCase():e.key);if(!action)return;e.preventDefault();if(action==='help'){alert('A approve · R fokus catatan · U uncertain · S/D atau ←/→ navigasi. Khusus Dataset 2: X XML benar, Y YOLO benar (simpan revise); 1 YOLO, 3 XML, 5 keduanya.');return}if(action==='prev'||action==='next'){navigateTo(index+(action==='prev'?-1:1));return}if(['yolo','xml','both'].includes(action)){if(dataset==='d2'){boxMode=action;draw()}return}if(action==='edit'){document.querySelector('#notes').focus();return}if((action==='xml-correct'||action==='yolo-correct')&&dataset!=='d2')return;const note=document.querySelector('#notes');if(action==='xml-correct'||action==='yolo-correct'){const preset=action==='xml-correct'?'xml benar, yolo salah':'yolo benar, xml salah';note.value=note.value.trim() ? note.value.trim()+'; '+preset : preset;}saving=true;try{await save(items[index],['xml-correct','yolo-correct'].includes(action)?'revise':action)}catch(err){alert('Gagal menyimpan: '+err.message)}finally{saving=false}})}
document.querySelector("#prev").onclick=()=>{navigateTo(index-1)};document.querySelector("#next").onclick=()=>{navigateTo(index+1)};document.querySelector("#jump-go").onclick=()=>{if(saving)return;const n=jumpIndex(document.querySelector("#jump-number").value,items.length);document.querySelector("#jump-error").textContent=n===null?`Masukkan nomor 1–${items.length}`:"";if(n!==null)navigateTo(n)};document.querySelector("#jump-number").onkeydown=e=>{if(e.key==="Enter")document.querySelector("#jump-go").click()};document.querySelector("#grid-prev").onclick=()=>{gridOffset--;renderGrid()};document.querySelector("#grid-next").onclick=()=>{gridOffset++;renderGrid()};window.addEventListener("beforeunload",e=>{if(drafts.size){e.preventDefault();e.returnValue=""}});document.querySelector("#grid-page-go").onclick=()=>{const g=gridPage(items,gridFilter,gridOffset,QUEUE_SIZE),n=jumpIndex(document.querySelector("#grid-page-jump").value,g.pages);document.querySelector("#grid-page-jump").setAttribute("aria-invalid",String(n===null));document.querySelector("#grid-jump-error").textContent=n===null?`Masukkan halaman 1–${g.pages}`:"";if(n!==null){gridOffset=n;renderGrid()}};document.querySelector("#grid-page-jump").onkeydown=e=>{if(e.key==="Enter")document.querySelector("#grid-page-go").click()};installShortcuts();load("d2");
</script></html>'''


if __name__ == "__main__":
    server = make_server()
    print(f"Dataset review ready: http://{server.server_address[0]}:{server.server_port}")
    server.serve_forever()
