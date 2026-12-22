import csv
import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dataset_review_app as review_app


class ReviewAppTests(unittest.TestCase):
    def test_workstation_has_compact_queue_and_safe_reviewer_persistence(self):
        page = review_app.PAGE
        self.assertIn('class="queue-chip', page)
        self.assertIn('localStorage.setItem("reviewer-name"', page)
        self.assertIn('localStorage.getItem("reviewer-name"', page)
        self.assertIn('Otomatis lanjut setelah tersimpan', page)
        self.assertIn('minmax(0,1fr)', page)
        self.assertNotIn('${i+1}<br>${esc(status)}', page)

    def test_review_workspace_explains_navigation_and_saving(self):
        page = review_app.PAGE
        self.assertIn('aria-label="Pilih dataset"', page)
        self.assertIn('Filter hanya mengubah daftar ini', page)
        self.assertIn('Tidak ada item dengan status ini.', page)
        self.assertIn('Pilih keputusan untuk menyimpan reviewer dan catatan.', page)
        self.assertIn('Status tersimpan:', page)
        self.assertIn('aria-describedby="jump-error"', page)

    def test_conventional_dataset_and_page_controls(self):
        import subprocess
        page = review_app.PAGE
        self.assertIn('<nav id="tabs" class="tabs"', page)
        self.assertIn('data-dataset="${k}"', page)
        self.assertIn('aria-pressed="${key===gridFilter}"', page)
        self.assertNotIn('<select id="grid-filter"', page)
        self.assertIn('aria-label="Navigasi halaman status"', page)
        self.assertIn('aria-current="page"', page)
        js = page.split('function pageNumbers(', 1)[1].split('function renderGrid(', 1)[0]
        program = 'function pageNumbers(' + js + '''
console.log(JSON.stringify([pageNumbers(0,1),pageNumbers(0,10),pageNumbers(4,10),pageNumbers(9,10),pageNumbers(2,5)]));'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), [[1], [1,2,None,10], [1,None,4,5,6,None,10], [1,None,9,10], [1,2,3,4,5]])

    def test_visible_shortcut_guide_matches_keyboard_actions(self):
        page = review_app.PAGE
        for description in (
            'S / ←: item sebelumnya', 'D / →: item berikutnya',
            'A: approve', 'R: fokus catatan', 'U: uncertain',
            'X: XML benar', 'Y: YOLO benar',
            '1: tampilkan YOLO', '3: tampilkan XML', '5: tampilkan keduanya',
            '?: bantuan', 'tidak aktif saat mengetik',
        ):
            self.assertIn(description, page)
        self.assertIn("['INPUT','TEXTAREA','SELECT'].includes(target.tagName)", page)
        self.assertIn('target.isContentEditable', page)

    def test_grid_filters_paginates_and_validates_numeric_jumps(self):
        import subprocess
        js = review_app.PAGE.split('function gridPage(', 1)[1].split('function renderGrid(', 1)[0]
        program = 'function gridPage(' + js + '''
const rows=Array.from({length:105},(_,i)=>({review:{decision:i%2?'approve':null}}));
console.log(JSON.stringify([gridPage(rows,'all',1,50),gridPage(rows,'pending',1,50),gridPage(rows,'reject',4,50),jumpIndex('105',105),jumpIndex('0',105),jumpIndex('1.5',105),jumpIndex('106',105)]));
'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, check=True)
        all_page, pending, empty, *jumps = json.loads(result.stdout)
        self.assertEqual(all_page['indices'], list(range(50, 100)))
        self.assertEqual(pending['indices'], [100, 102, 104])
        self.assertEqual(empty['indices'], [])
        self.assertEqual(jumps, [104, None, None, None])

    def test_pagination_renders_filtered_ranges_and_navigation_states(self):
        import subprocess
        js = review_app.PAGE.split('function gridPage(', 1)[1].split('function boxRect(', 1)[0]
        program = '''let items=Array.from({length:105},(_,i)=>({review:{decision:i%2?'approve':null}})),index=0,gridOffset=0,gridFilter='all',saving=false;
const QUEUE_SIZE=32;const elements={'#grid-page-jump':{removeAttribute:()=>{}},'#grid-page-go':{},'#grid-jump-error':{},'#grid-filter':{querySelectorAll:()=>[]},'#grid-page':{},'#grid-pages':{querySelectorAll:()=>[]},'#grid-prev':{},'#grid-next':{},'#status-grid':{querySelectorAll:()=>[]}};
const document={querySelector:s=>elements[s]},esc=s=>s;
function gridPage(''' + js + '''
function snapshot(){renderGrid();return [elements['#grid-page'].innerHTML,elements['#grid-prev'].disabled,elements['#grid-next'].disabled]}
let result=[snapshot()];gridOffset=3;result.push(snapshot());gridFilter='pending';gridOffset=1;result.push(snapshot());gridFilter='reject';result.push(snapshot());console.log(JSON.stringify(result));'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, check=True)
        first, last, filtered, empty = json.loads(result.stdout)
        for actual, text, previous, next_ in (
            (first, '1–32 dari 105 item', True, False),
            (last, '97–105 dari 105 item', False, True),
            (filtered, '33–53 dari 53 item', False, True),
            (empty, '0–0 dari 0 item', True, True),
        ):
            self.assertIn(text, actual[0])
            self.assertEqual(actual[1:], [previous, next_])
        self.assertIn('aria-label="Navigasi halaman status"', review_app.PAGE)
        self.assertIn('role="status" aria-atomic="true"', review_app.PAGE)

    def test_drafts_are_keyed_by_dataset_and_item(self):
        import subprocess
        js = review_app.PAGE.split('function rememberDraft()', 1)[1].split('function gridPage(', 1)[0]
        program = '''let dataset='d1',index=0,items=[{id:'a'},{id:'b'}],drafts=new Map();
const fields={'#reviewer':{value:'Ana'},'#notes':{value:'unsaved'}};
const document={querySelector:s=>fields[s]};
function rememberDraft()''' + js + '''
rememberDraft();index=1;fields['#notes'].value='other';rememberDraft();
console.log(JSON.stringify([...drafts]));'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), [['d1:a', {'reviewer': 'Ana', 'notes': 'unsaved'}], ['d1:b', {'reviewer': 'Ana', 'notes': 'other'}]])
        self.assertIn('beforeunload', review_app.PAGE)

    def test_navigation_preserves_unsaved_fields_and_updates_grid_after_save(self):
        self.assertIn('function rememberDraft()', review_app.PAGE)
        self.assertIn('rememberDraft();', review_app.PAGE)
        self.assertIn('renderGrid();', review_app.PAGE)
        self.assertIn('id="grid-filter"', review_app.PAGE)
        self.assertIn('id="jump-number"', review_app.PAGE)

    def test_dataset2_items_include_drawable_annotation_boxes(self):
        item = next(x for x in review_app._items_d2() if x["id"] == "Pothole-057")
        self.assertEqual(item["details"]["image_width"], 309)
        self.assertEqual(item["details"]["image_height"], 412)
        self.assertEqual(item["details"]["boxes"][0]["xml"], {"x": 82.0, "y": 241.0, "width": 94.0, "height": 68.0, "class": "pothole"})
        self.assertAlmostEqual(item["details"]["boxes"][0]["yolo"]["x"], 82.0001025)
        self.assertEqual(item["details"]["boxes"][0]["yolo"]["class"], "0")
        self.assertIn('id="overlay"', review_app.PAGE)
        self.assertIn('class="box-toggle"', review_app.PAGE)

    def test_overlay_renders_all_comparison_pairs(self):
        import subprocess
        overlay = review_app.PAGE.split('function boxRect(', 1)[1].split('function draw()', 1)[0]
        script = 'let boxMode="both"; const esc=x=>x; function boxRect(' + overlay + '''
const b={x:1,y:2,width:3,height:4,class:"pothole"};
const svg=overlay({boxes:[{width:100,height:100,xml:b,yolo:b},{width:100,height:100,xml:b,yolo:b}]});
console.log((svg.match(/<rect /g)||[]).length);
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), '4')

    def test_keyboard_shortcut_dispatch(self):
        import subprocess
        js = review_app.PAGE.split('function shortcutAction(', 1)[1].split('function installShortcuts(', 1)[0]
        program = 'function shortcutAction(' + js + '''
console.log(JSON.stringify(['a','r','x','y','u','1','3','5','ArrowLeft','ArrowRight','s','d','?'].map(shortcutAction)));
'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), ['approve','edit','xml-correct','yolo-correct','uncertain','yolo','xml','both','prev','next','prev','next','help'])

    def test_decision_handler_advances_after_successful_save(self):
        save_js = review_app.PAGE.split("async function save(item,decision)", 1)[1].split("document.querySelector(\"#prev\")", 1)[0]
        self.assertIn("if(!res.ok)", save_js)
        self.assertLess(save_js.index("if(!res.ok)"), save_js.index("index+=1;syncQueuePage();draw()"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.outside = self.root / "outside.jpg"
        self.outside.write_bytes(b"not an image")
        (self.source / "photo.jpg").write_bytes(b"image-bytes")
        self.review_file = self.root / "reviews.json"
        self.items = [{"id": "sample-1", "dataset": "d3", "split": "train", "image": "photo.jpg", "label": "0 0.5 0.5 0.2 0.2"}]
        self.store = review_app.ReviewStore(self.review_file)
        self.server = review_app.make_server("127.0.0.1", 0, self.source, self.items, self.store)
        self.thread = __import__("threading").Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def get_json(self, path):
        with urlopen(self.base + path) as response:
            return json.loads(response.read())

    def test_item_listing_and_summary(self):
        self.assertEqual(self.get_json("/api/items?dataset=d3")["items"][0]["id"], "sample-1")
        self.assertEqual(self.get_json("/api/status")["datasets"]["d3"]["pending"], 1)

    def test_review_persists_without_touching_source(self):
        body = json.dumps({"dataset": "d3", "item_id": "sample-1", "decision": "approve", "reviewer": "R", "notes": "ok"}).encode()
        req = Request(self.base + "/api/review", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.get_json("/api/status")["datasets"]["d3"]["approved"], 1)
        self.assertEqual(self.outside.read_bytes(), b"not an image")

    def test_invalid_decision_rejected(self):
        body = json.dumps({"dataset": "d3", "item_id": "sample-1", "decision": "delete"}).encode()
        req = Request(self.base + "/api/review", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(HTTPError) as error:
            urlopen(req)
        self.assertEqual(error.exception.code, 400)

    def test_image_route_serves_only_source_file(self):
        with urlopen(self.base + "/api/image/d3/sample-1") as response:
            self.assertEqual(response.read(), b"image-bytes")
        with self.assertRaises(HTTPError) as error:
            urlopen(self.base + "/api/image/d3/unknown")
        self.assertEqual(error.exception.code, 404)

    def test_directory_traversal_is_rejected(self):
        with self.assertRaises(HTTPError) as error:
            urlopen(self.base + "/api/file/d1/../../outside.jpg")
        self.assertEqual(error.exception.code, 404)

    def test_csv_contains_saved_reviews(self):
        self.store.save("d3", "sample-1", {"decision": "uncertain", "reviewer": "R", "notes": "check"})
        with urlopen(self.base + "/api/export.csv") as response:
            rows = list(csv.DictReader(response.read().decode().splitlines()))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "uncertain")


if __name__ == "__main__":
    unittest.main()
