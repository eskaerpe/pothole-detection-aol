"""Jalankan aplikasi dengan model ONNX nyata (P09). Hanya loopback, port tetap.

Contoh (dari folder repo):
    .venv/bin/python scripts/demo_real.py                       # prompt password
    .venv/bin/python scripts/demo_real.py --seed-demo           # + data contoh dashboard prioritas
    POTHOLE_DEMO_PASSWORD='minimal-12-karakter' .venv/bin/python scripts/demo_real.py --port 8000
Model default: models/final/best.onnx (SHA diverifikasi dari berkas .sha256 di sampingnya).
Model lama (models/pretrained/best.onnx) tidak diubah; ganti dengan --model.
"""
import argparse
import getpass
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DEFAULT_MODEL = ROOT / 'models' / 'final' / 'best.onnx'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default=str(DEFAULT_MODEL))
    ap.add_argument('--port', type=int, default=8000)
    ap.add_argument('--conf', default='0.25', help='ambang kepercayaan deteksi')
    ap.add_argument('--interval', default='1.0', help='detik antar frame sampel')
    ap.add_argument('--data-dir', default=None, help='folder DB+media (default: folder baru di /tmp)')
    ap.add_argument('--seed-demo', action='store_true',
                    help='tambah data contoh dashboard prioritas (6 ruas, bertanda "contoh") ke database demo')
    args = ap.parse_args()
    for name in list(os.environ):
        if name.startswith('POTHOLE_') and name != 'POTHOLE_DEMO_PASSWORD':
            del os.environ[name]
    password = os.environ.pop('POTHOLE_DEMO_PASSWORD', None)
    if not password:
        password = getpass.getpass('Password admin (minimal 12 karakter): ')
    if len(password.strip()) < 12:
        raise SystemExit('Password terlalu pendek')
    from app.auth import hash_password
    os.umask(0o077)
    root = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix='pothole-real-', dir='/tmp'))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ.update({
        'POTHOLE_ADMIN_PASSWORD_HASH': hash_password(password),
        'POTHOLE_DATABASE_PATH': str(root / 'db.sqlite'),
        'POTHOLE_PRIVATE_STORAGE_PATH': str(root / 'private'),
        'POTHOLE_LOCAL_INSECURE_COOKIE': '1',
        'POTHOLE_ONNX_MODEL_PATH': args.model,
        'POTHOLE_DETECTION_THRESHOLD': args.conf,
        'POTHOLE_SAMPLE_INTERVAL_SECONDS': args.interval,
    })
    if args.seed_demo:
        from scripts.seed_priority_demo import seed
        added = seed(str(root / 'db.sqlite'))['segments_added']
        print('Data contoh dashboard:', ', '.join(added) if added else 'sudah ada')
    import uvicorn
    print(f'Data: {root}\nBuka http://127.0.0.1:{args.port}/  (admin: /admin)', flush=True)
    uvicorn.run('app.main:app', host='127.0.0.1', port=args.port, log_level='info')


if __name__ == '__main__':
    main()
