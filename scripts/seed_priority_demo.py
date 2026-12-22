"""Isi database dengan data contoh dashboard prioritas (6 ruas di Bandung, satu siklus lampau).

    python scripts/seed_priority_demo.py --db /jalur/ke/db.sqlite [--force]

Data contoh bertanda source='contoh' dan tidak pernah menimpa atau menghapus data nyata.
Ruas contoh yang sudah ada dilewati, jadi aman dijalankan ulang (--force hanya mengizinkan
pemanggilan ulang tanpa pesan peringatan).
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def seed(db_path):
    from app.batch_store import BatchStore
    from app.priority_store import PriorityStore

    BatchStore(db_path).initialize()
    store = PriorityStore(db_path)
    store.initialize()
    return store.seed_demo()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', required=True, help='jalur berkas SQLite aplikasi')
    ap.add_argument('--force', action='store_true', help='jalankan ulang walau data contoh sudah ada')
    args = ap.parse_args()
    result = seed(args.db)
    if result['segments_added']:
        print('Ruas contoh ditambahkan:', ', '.join(result['segments_added']))
    elif args.force:
        print('Semua ruas contoh sudah ada; tidak ada yang ditambahkan.')
    else:
        raise SystemExit('Data contoh sudah ada (tidak ada yang ditambahkan). Gunakan --force bila memang disengaja.')


if __name__ == '__main__':
    main()
