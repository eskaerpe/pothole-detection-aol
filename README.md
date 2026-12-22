# Deteksi Lubang Jalan (Pothole Detection) – AoL AI COMP6468031

Aplikasi web untuk laporan kondisi jalan: publik mengunggah video, admin menjalankan deteksi lubang jalan dengan model **YOLOv8 (format ONNX, CPU)**, admin meninjau hasilnya, lalu ruas jalan diurutkan di **dashboard prioritas** untuk pemerintah dengan verifikasi status berkala.

Teknologi: Python 3.11, FastAPI, Jinja2 + JavaScript biasa, SQLite, onnxruntime, FFmpeg.

## Mulai dari sini

| Ingin tahu | Buka |
|---|---|
| Ringkasan project, status, model, batasan | [docs/README.md](docs/README.md) |
| Cara menjalankan demo dan tes | [docs/menjalankan.md](docs/menjalankan.md) |
| Model, dataset, metrik validasi dan test | [docs/model.md](docs/model.md) |
| Letak setiap folder dan berkas (termasuk pemetaan lokasi lama ke baru) | [docs/peta-berkas.md](docs/peta-berkas.md) |

Menjalankan demo (di WSL, dari folder ini):

```sh
.venv/bin/python scripts/demo_real.py --seed-demo
# buka http://127.0.0.1:8000/  (admin: /admin, dashboard: /dashboard, verifikasi: /verifikasi)
```

Aplikasi memakai fitur sistem berkas POSIX, jadi harus dijalankan di Linux/WSL, bukan Windows biasa. Alasannya ada di [docs/menjalankan.md](docs/menjalankan.md).

## Struktur folder

```
pothole-detection-aol/
├── README.md               halaman ini
├── requirements.txt        dependensi aplikasi (Python 3.11)
├── pytest.ini              konfigurasi tes
├── app/                    SOURCE CODE aplikasi web (FastAPI)
│   ├── main.py             titik masuk, semua rute
│   ├── onnx_detector.py    pemanggil model ONNX
│   ├── worker.py, batch_store.py, video_processing.py, ...
│   ├── priority_store.py, priority_routes.py   dashboard prioritas + verifikasi
│   ├── templates/          halaman HTML (publik, admin, pemerintah)
│   └── static/             CSS dan JavaScript
├── scripts/                skrip pendukung: demo_real.py (menyalakan demo), seed data contoh,
│                           buat_zip_submission.py, serta skrip kurasi dataset
├── tests/                  tes otomatis (pytest + tes browser)
├── models/
│   ├── final/              MODEL FINAL: best.onnx (dipakai aplikasi), best.pt, metrik, grafik
│   ├── pretrained/         bobot awal PeterHdd (sebelum fine-tune)
│   └── pothole-baseline.json
├── training/               skrip training, evaluasi test, cek ONNX, verifikasi dataset
│   └── runs/               log mentah hasil training (tidak perlu di-zip)
├── notebooks/              notebook Colab/CPU yang dipakai saat pengembangan
├── data/                   dataset mentah, dataset final, video contoh (tidak perlu di-zip)
├── docs/                   dokumentasi
│   ├── README.md, model.md, menjalankan.md, batasan.md, keputusan.md, peta-berkas.md, ...
│   ├── dashboard-prioritas/   desain, rencana implementasi, alur demo
│   ├── presentasi/            pitch deck (.figcraft), brief, gambar slide
│   ├── teknis/                spesifikasi teknis (PRD, arsitektur, kontrak data, keamanan)
│   └── riwayat-pengembangan/  catatan kronologis (STATUS, EVIDENCE, rencana per fase)
└── _arsip/                 berkas lama yang tidak dipakai lagi (tidak dihapus, tidak perlu di-zip)
```

## Lokasi penting

- **Source code aplikasi**: `app/` (dijalankan lewat `scripts/demo_real.py`).
- **Model ONNX yang dipakai aplikasi**: `models/final/best.onnx` (SHA-256 di `models/final/best.onnx.sha256`). Bisa diganti lewat `--model` atau variabel lingkungan `POTHOLE_ONNX_MODEL_PATH`.
- **Bobot PyTorch hasil training**: `models/final/best.pt`.
- **Hasil evaluasi**: `models/final/README.md`, `summary.json`, `test-eval.json`, `results.csv`, folder `plots/`.
- **Skrip training**: `training/train_final.py` (konfigurasi model final), `training/train_baseline.py` (konfigurasi dasar + fungsi bantu), `training/evaluate_test.py` (evaluasi test sekali, bersegel), `training/check_onnx.py`.
- **Dataset final**: `data/dataset-final.zip` (sudah diekstrak di `data/dataset-final/`).

## Membuat zip untuk pengumpulan

```sh
python scripts/buat_zip_submission.py            # hasil: submission-pothole-detection.zip di folder ini
python scripts/buat_zip_submission.py --tanpa-pt # versi lebih kecil, tanpa best.pt
```

Isi zip dan yang sengaja tidak ikut dijelaskan di [docs/peta-berkas.md](docs/peta-berkas.md#isi-zip-pengumpulan).
