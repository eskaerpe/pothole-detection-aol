"""Run isolated Chromium UI regression checks; no production review data is used."""
import sys, tempfile, threading, subprocess
import argparse

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--chromium", required=True, help="Path to a cached Chromium executable")
args = parser.parse_args()
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
import dataset_review_app as app
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / 'image.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="#4f6255"/></svg>')
    items = [{'dataset':'d2', 'id':str(i), 'image':'image.svg', 'label':f'Fixture {i}', 'details':{'boxes':[{'width':1280,'height':720,'xml':{'x':10,'y':10,'width':100,'height':100,'class':'pothole'}}]}} for i in range(280)]
    items.extend([
        {'dataset':'d3', 'id':'multi', 'image':'image.svg', 'label':'Multi', 'details':{'label_status':'valid', 'boxes':[{'x':.1,'y':.2,'width':.3,'height':.4,'class':'0'}, {'x':.5,'y':.6,'width':.1,'height':.2,'class':'0'}]}},
        {'dataset':'d3', 'id':'empty', 'image':'image.svg', 'label':'Empty', 'details':{'label_status':'empty', 'boxes':[]}},
        {'dataset':'d3', 'id':'missing', 'image':'image.svg', 'label':'Missing', 'details':{'label_status':'missing', 'boxes':[]}},
        {'dataset':'d3', 'id':'malformed', 'image':'image.svg', 'label':'Malformed', 'details':{'label_status':'malformed', 'invalid_lines':[2], 'boxes':[{'x':.1,'y':.2,'width':.3,'height':.4,'class':'0'}]}}
    ])
    store = app.ReviewStore(root / 'reviews.json')
    for i in range(40): store.save('d2', str(i), {'decision':'approve', 'reviewer':'fixture','notes':''})
    server = app.make_server(port=0, root=root, items=items, store=store)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chrome = subprocess.Popen([args.chromium,'--headless','--no-sandbox','--disable-gpu','--remote-debugging-port=9239',f'--user-data-dir={root / "chrome"}','about:blank'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import urllib.request, time
        for _ in range(100):
            try:
                urllib.request.urlopen('http://127.0.0.1:9239/json/version'); break
            except OSError: time.sleep(.05)
        result = subprocess.run(['node','tests/review_workspace_browser.mjs','http://127.0.0.1:9239',f'http://127.0.0.1:{server.server_port}/'], cwd=REPO)
        sys.exit(result.returncode)
    finally:
        chrome.terminate(); chrome.wait(); server.shutdown()
