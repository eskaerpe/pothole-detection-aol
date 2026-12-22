import json
from pathlib import Path
import sys
import tempfile
import zipfile

from app.p08_package import check, dump, sha
from scripts.build_development import build


def unpack(archive, expected, dest):
    import hashlib
    import shutil
    import zipfile
    from pathlib import PurePosixPath

    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("SHA-256 ZIP berbeda")
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        if len(entries) > 3000 or sum(e.file_size for e in entries) > 4_000_000_000:
            raise ValueError("Arsip melebihi batas")
        for e in entries:
            path = PurePosixPath(e.filename)
            if (path.is_absolute() or ".." in path.parts or "\\" in e.filename or
                    e.is_dir() or e.file_size > 100_000_000 or path.as_posix() != e.filename):
                raise ValueError("Entri ZIP tidak aman")
        dest.mkdir(mode=0o700)
        for e in entries:
            target = dest/e.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(e) as src, target.open("xb") as out:
                shutil.copyfileobj(src, out)


def notebook(digest, release):
    import inspect
    cells = []

    def add(kind, content):
        cell = dict(cell_type=kind, id=f"p08-{len(cells)}", metadata={},
                    source=content.strip().splitlines(keepends=True))
        if kind == "code":
            compile(content, "Pothole.ipynb", "exec")
            cell.update(outputs=[], execution_count=None)
        cells.append(cell)

    add("markdown", """# Pothole · Pengembangan
Gunakan runtime privat baru. Letakkan kit.zip di /content setelah transfer diizinkan.
Sel pertama memeriksa kode dan dependensi. Jalankan satu operasi per runtime.
Gunakan model dan data yang telah disetujui untuk operasi itu.""")
    add("code", """import sys, tempfile, json, importlib.metadata
from pathlib import Path
""" + inspect.getsource(unpack) + f"""
base = Path('/content')
scratch = Path(tempfile.mkdtemp(dir=base))
root = scratch/'kit'
release = '{release}'
unpack(base/'kit.zip', '{digest}', root)
if any(k == 'app' or k.startswith('app.') for k in sys.modules):
    raise RuntimeError('Mulai runtime baru')
sys.dont_write_bytecode = True
sys.path.insert(0, str(root))
print(sys.version)
missing = []
for line in (root/'requirements-cpu.txt').read_text().splitlines():
    name, version = line.split('==')
    try:
        print(name, importlib.metadata.version(name), 'versi uji lokal', version)
    except importlib.metadata.PackageNotFoundError:
        print(name, 'belum tersedia')
        missing.append(name)
for name in ('torch', 'ultralytics'):
    try:
        print(name, importlib.metadata.version(name))
    except importlib.metadata.PackageNotFoundError:
        print(name, 'belum tersedia; diperlukan untuk training')
if missing:
    raise RuntimeError('Dependensi CPU belum tersedia: ' + ', '.join(missing))
from app.p08_package import sha, inventory, load_data
from app.p08_run import run
if sha(root/'release.json') != release or inventory(root) != json.loads((root/'release.json').read_bytes())['files']:
    raise ValueError('Inventaris kode berubah')
""")
    add("markdown", """## Data
Untuk baseline dan compare gunakan dataset.zip yang berisi validasi. Untuk train gunakan paket train dan valid.
Isi mode di sel berikut. Untuk video dan export, biarkan digest data kosong.
Untuk mode lain masukkan kedua digest dari catatan rilis data.""")
    add("code", """mode = ''
archive_sha = ''
data_sha = ''
data = scratch/'data'
if mode in ('baseline','compare','train') and archive_sha and data_sha:
    unpack(base/'dataset.zip', archive_sha, data)
    rows = load_data(data, data_sha, purpose='development' if mode == 'train' else 'validation')
    print({s:sum(r['split']==s for r in rows) for s in ('train','valid')})
""")
    add("markdown", """## Jalankan satu pekerjaan
Isi mode dan referensi izin sesuai README. Pilihan baseline dan video memakai best.onnx.
Train memakai best.pt setelah gap baseline disetujui. Export memakai tuned.pt dan compare memakai tuned.onnx.
Periksa hasil di folder output. Simpan digest complete.json. Folder scratch memuat data privat.""")
    add("code", """cfg = dict(approved='', authorization_ref='', operator='', license_ref='', class_ref='',
           confidence=0.25, nms_iou=0.45, match_iou=0.5, baseline_gap_ref='',
           colab_approval_ref='', training_record_ref='', trained_sha256='', trained_bytes=0)
if mode and cfg['approved'] == mode:
    weights = {'baseline':'best.onnx','video':'best.onnx','train':'best.pt',
               'export':'tuned.pt','compare':'tuned.onnx'}
    cfg.update(mode=mode, model=str(base/weights[mode]), release_sha256=release)
    if mode == 'video':
        cfg.update(input=str(base/'clip.mp4'), input_sha256='', domain='', trip='')
    elif mode != 'export':
        cfg.update(input=str(data), input_sha256=data_sha)
    output = base/('output-'+mode)
    print('Folder output:', output)
    print('SHA-256 complete.json:', run(cfg, output))
    if mode == 'train':
        checkpoint = output/'tune/weights/best.pt'
        print('Checkpoint:', checkpoint)
        print('SHA-256 checkpoint:', sha(checkpoint))
        print('Ukuran checkpoint (byte):', checkpoint.stat().st_size)
    if (output/'results.json').exists():
        result = json.loads((output/'results.json').read_bytes())
        print(len(result['frames']), 'frame', result['metrics'])
""")
    return dict(nbformat=4, nbformat_minor=5, cells=cells,
                metadata=dict(kernelspec=dict(name="python3", language="python", display_name="Python 3")))


def bundle(out):
    out.mkdir(mode=0o700)
    archive = out/"kit.zip"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"code"
        release = build(root)
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(root).as_posix())
        check(zipfile.is_zipfile(archive), "archive")
        dump(out/"Pothole.ipynb", notebook(sha(archive), release))
    dump(out/"checksums.json", {p.name:sha(p) for p in out.iterdir()})


if __name__ == "__main__":
    bundle(Path(sys.argv[1]))
