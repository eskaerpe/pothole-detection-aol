# Menjalankan demo, setup training GPU lokal, dan reproduksi

## 1. Demo aplikasi di WSL

### Mengapa harus WSL (tidak bisa di Windows asli)

Aplikasi memakai fitur sistem berkas POSIX untuk menyimpan media privat dengan aman: membuka direktori dengan `O_DIRECTORY`/`O_NOFOLLOW`, operasi relatif ke direktori (`dir_fd`), cek pemilik dan mode tepat `0700` (`geteuid`), serta `rename` tanpa menimpa. Bukti: `app/attempt_publication.py` (baris yang memeriksa `O_DIRECTORY`, `O_NOFOLLOW`, `O_NONBLOCK`, `geteuid` dan menolak direktori tanpa mode 0700), juga `app/private_upload.py`, `app/private_evidence.py`, `app/storage_quota.py`. Python Windows tidak menyediakan fitur-fitur itu, dan direktori di `/mnt/c` atau `/mnt/d` WSL tidak memiliki izin Unix sungguhan, sehingga aplikasi menolaknya (README.md). Karena itu: kode boleh berada di `D:\Coding\pothole-detection-aol` (diakses `/mnt/d/...`), tetapi **data demo harus di filesystem Linux** (bawaan `demo_real.py`: folder baru di `/tmp`). Konsekuensi: data demo di `/tmp` hilang saat WSL/komputer dimatikan, kecuali memakai `--data-dir <jalur Linux>`. Ini bukan keputusan desain produk, melainkan batasan yang diwariskan dari hardening penyimpanan privat; port ke Windows belum direncanakan.

Prasyarat: WSL dengan Python 3.11, `.venv` di folder repo berisi `requirements.txt` (onnxruntime 1.32.0 sudah ada di `.venv` pengguna, tercatat di panduan GPU), FFmpeg dengan libx264 dan ffprobe.

### Perintah

```sh
cd /mnt/d/Coding/pothole-detection-aol
.venv/bin/python scripts/demo_real.py --seed-demo
# lalu masukkan password admin (minimal 12 karakter); dibuat baru setiap start
# atau: POTHOLE_DEMO_PASSWORD='minimal-12-karakter' .venv/bin/python scripts/demo_real.py --seed-demo
```

Buka `http://127.0.0.1:8000/` (halaman publik), `/admin` (admin), `/dashboard` dan `/verifikasi` (dashboard prioritas; login admin yang sama). Hanya loopback, port bawaan 8000.

Opsi `demo_real.py`: `--model` (bawaan `models/final/best.onnx`; hash diverifikasi dari berkas `.sha256` di sampingnya), `--conf` (ambang, bawaan 0,25), `--interval` (detik antar frame, bawaan 1,0), `--data-dir` (database + media), `--port`, `--seed-demo` (6 ruas contoh bertanda "contoh").

Catatan perilaku: login admin dibatasi laju (HTTP 429 setelah beberapa percobaan salah); `POTHOLE_LOCAL_INSECURE_COOKIE=1` diatur skrip demo agar cookie bekerja di HTTP loopback dan **hanya untuk demo lokal**, tidak untuk jaringan atau produksi; batas unggah 30 MB, durasi 60 detik, resolusi maks 1920x1080.

Alur peragaan lima menit untuk dashboard prioritas: `docs/dashboard-prioritas/demo.md`. Alur demo dasar (unggah, proses, tinjau): `docs/teknis/demo-lokal.md`.

### Status uji di mesin pengguna

Pemilik mengonfirmasi di demo WSL bahwa slider video dan tombol "Putar di video" berfungsi (EVIDENCE.md, 15 Des 21.12 WIB). Yang **belum tercatat** diuji di WSL Python 3.11 milik pengguna: halaman admin versi 3 secara menyeluruh, dashboard prioritas dan verifikasi, serta pytest penuh. Semuanya diuji di cloud (Python 3.13, Chrome headless). Disarankan menjalankan pytest dan satu putaran demo sebelum presentasi (lihat langkah-lanjutan.md (hanya lokal)).

Menjalankan tes (dari folder repo di WSL): `.venv/bin/python -m pytest -q -p no:cacheprovider`. Tes browser: `scripts/run_p07_browser_qa.py` (perlu Node dan Chromium; di cloud dipakai symlink Chromium ke `~/.cache/ms-playwright`). Tes E2E mewajibkan target sentuh minimal 44 px pada lebar 390 px. Kegagalan yang diketahui: 15 tes gagal dan 8 error pada tes Colab/notebook/dataset bila berkas pendukungnya tidak ada; tes "409 save handler" di E2E pernah gagal sekali dari empat run karena peka waktu.

## 2. Setup training GPU lokal

Training dilakukan di Windows langsung (bukan WSL) dengan PowerShell, di environment terpisah supaya mudah dibuang. Catatan lengkap bertahap dan log: docs/panduan-training-gpu-lokal.md (hanya lokal). Ringkasan yang terbukti berhasil:

| Hal | Nilai tercatat |
|---|---|
| Perangkat | Laptop Lenovo LOQ, GPU RTX 5050 Laptop 8 GB, driver 595.95 (CUDA 13.2) |
| Python | 3.11.9 lewat `py -3.11` (Python bawaan 3.14 terlalu baru untuk PyTorch CUDA di Windows) |
| Env | `.venv-train` di folder repo (ada di `.gitignore`) |
| PyTorch | `torch 2.9.1+cu128`, `torchvision 0.24.1+cu128`; seri RTX 50 (Blackwell) butuh build **cu128** |
| Ultralytics | `ultralytics==8.4.7` |
| Jebakan | Memasang ultralytics menimpa torch dengan build CPU; pasang ulang torch cu128 dengan `--force-reinstall --no-deps` |
| Jebakan | CUDA tidak terdeteksi bila laptop memakai baterai/mode hemat daya: colok charger dan pakai mode kinerja |
| Pip | Gunakan `--no-cache-dir` (disk terbatas) |

Perintah inti:

```powershell
py -3.11 -m venv .venv-train
.\.venv-train\Scripts\Activate.ps1
python -m pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cu128
python -m pip install --no-cache-dir ultralytics==8.4.7
python -m pip install --no-cache-dir --force-reinstall --no-deps torch==2.9.1 torchvision==0.24.1 --index-url https://download.pytorch.org/whl/cu128
python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

## 3. Mereproduksi model

Syarat: `data/dataset-final.zip` (SHA-256 `6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0`) diekstrak ke `data/dataset-final/`, dan bobot awal PeterHdd `models/pretrained/best.pt` (SHA-256 `af2ac6ce7bfec72e71643659ac946caf80ced84869e526a60135c457abfbb200`). Dari folder repo, PowerShell, env aktif, laptop dicolok:

```powershell
python training\verify_dataset.py          # cek hash per berkas data v10
python training\train_baseline.py --smoke      # cek CUDA, data, hash; tanpa training
python training\train_baseline.py              # v10: 30 epoch, sekitar 17 menit
python training\train_final.py --smoke
python training\train_final.py               # exp1: 60 epoch maks, tercatat sekitar 35 sampai 40 menit
```

Skrip menyalin hasil final ke `_arsip/weights/p08-v10-<...>-<TANGGAL>/` dan tidak menimpa folder yang sudah ada; `--resume` melanjutkan, `--export-only <run>` menyalin ulang. Seed 42, batch 8 (turun otomatis 4 lalu 2 bila VRAM habis). Hasil bisa sedikit berbeda antar mesin/versi meski seed sama; reproduksi bit-per-bit tidak diuji.

Ekspor ONNX exp1 dilakukan di cloud CPU dengan versi yang sama (ultralytics 8.4.7, torch 2.9.1 CPU, onnx 1.23.2, onnxslim 0.1.100): opset 22, imgsz 640, batch 1, statis, simplify, FP32, tanpa NMS. `training/check_onnx.py` hanya **memeriksa** hasil ekspor (konsistensi vs PyTorch, latensi; keluaran `onnx-check.json`), bukan mengekspor. Skrip/perintah ekspor persisnya tidak tersimpan sebagai berkas di repo, hanya parameternya yang tercatat; untuk mengulang, tuliskan dulu perintah ekspornya (misalnya `YOLO(best.pt).export(format="onnx", opset=22, imgsz=640, batch=1, simplify=True, dynamic=False)`; ini tebakan dari parameter tercatat, belum dijalankan ulang) lalu cocokkan hasilnya dengan `onnx-check.json`.

**Evaluasi test tidak boleh diulang**: `training/evaluate_test.py` menolak berjalan bila `test-eval.lock` atau `test-eval.json` sudah ada. Jika model baru dilatih, test sudah terpakai untuk exp1 dan tidak bersih lagi sebagai ukuran independen untuk keputusan model baru; sebaiknya siapkan test baru.

## 4. Pembersihan (usulan; jangan dilakukan tanpa izin)

Lihat [peta-berkas.md](peta-berkas.md) bagian berkas sementara.
