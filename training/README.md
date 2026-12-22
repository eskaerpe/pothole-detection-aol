# Training dan evaluasi model

Skrip untuk melatih ulang dan mengevaluasi model deteksi lubang jalan (YOLOv8 satu kelas `pothole`). Dijalankan di Windows (PowerShell) dengan GPU, di environment terpisah `.venv-train`. Langkah setup lengkap: docs/panduan-training-gpu-lokal.md (hanya lokal). Ringkasan metode dan hasil: [docs/model.md](../docs/model.md).

| Berkas | Fungsi |
|---|---|
| `train_final.py` | Training dengan konfigurasi **final** yang terpilih (60 epoch, patience 15, mixup 0,15, scale 0,7, LR kosinus). Menghasilkan model di `models/final/`. Memakai fungsi bantu dari `train_baseline.py` |
| `train_baseline.py` | Training konfigurasi dasar (30 epoch) sebagai pembanding, sekaligus fungsi bantu bersama (cek GPU, cek data, cek hash bobot, evaluasi) |
| `evaluate_test.py` | Evaluasi data **test satu kali saja**. Sudah dijalankan pada 15 Des 2026; skrip menolak berjalan lagi karena segel `models/final/test-eval.lock` sudah ada |
| `check_onnx.py` | Membandingkan `best.onnx` dengan `best.pt` pada gambar validasi dan mengukur latensi CPU |
| `verify_dataset.py` | Memeriksa hasil ekstrak dataset (`data/dataset-final/`) terhadap `dataset-manifest.json` (hash per berkas) |
| `dataset-manifest.json` | Daftar berkas dataset final beserta SHA-256 dan split-nya |
| `runs/` | Log mentah Ultralytics: `baseline/<RUN_ID>/`, `final/<RUN_ID>/`, `test-eval/`. Sumber asli dari salinan di `models/final/` |

Perintah (PowerShell, dari folder project, `.venv-train` aktif):

```powershell
python training\verify_dataset.py            # cek dataset
python training\train_final.py --smoke       # cek GPU, data, hash; tanpa training
python training\train_final.py               # training konfigurasi final
python training\check_onnx.py --n 20         # cek ONNX vs PyTorch
```

Data default: `data/dataset-final/` (hasil ekstrak `data/dataset-final.zip`). Bobot awal: `models/pretrained/best.pt` (PeterHdd, SHA-256 `af2ac6ce...b200`). Hasil training ulang disalin ke `models/hasil-training/<nama>-<tanggal>/` sehingga `models/final/` tidak pernah tertimpa.

Catatan: berkas `args.yaml`, `data.yaml`, dan `summary.json` di dalam `runs/` dan `models/final/` mencatat jalur absolut saat training dijalankan (lokasi lama `work\p08-v10-local\...`). Itu catatan sejarah dan sengaja tidak diubah.
