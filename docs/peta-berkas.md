# Peta berkas dan folder

Jalur relatif terhadap folder project `D:\Coding\pothole-detection-aol` (di WSL: `/mnt/d/Coding/pothole-detection-aol`). Folder dirapikan pada 17 Des 2026: berkas hanya **dipindah**, tidak ada yang dihapus. Pemetaan lokasi lama ke baru ada di bagian terakhir.

Berkas bertanda (hanya lokal) ada di komputer tim dan di zip pengumpulan, tetapi tidak diunggah ke GitHub.

## 1. Struktur

| Folder / berkas | Isi | Ikut zip? |
|---|---|---|
| `README.md` | Pintu masuk: ringkasan, struktur, lokasi penting | Ya |
| `requirements.txt`, `pytest.ini` | Dependensi aplikasi (Python 3.11), konfigurasi tes | Ya |
| `app/` | **Source code aplikasi web** (FastAPI): rute, worker, penyimpanan, detector ONNX, dashboard prioritas, template HTML, CSS/JS | Ya |
| `scripts/` | `demo_real.py` (menyalakan demo), `seed_priority_demo.py`, `buat_zip_submission.py`, skrip QA browser, skrip kurasi dataset | Ya |
| `tests/` | Tes otomatis pytest dan tes browser (`p07_browser_e2e.mjs`) | Ya |
| `models/final/` | **Model final**: `best.onnx` (dipakai aplikasi), `best.pt`, metrik, grafik, segel evaluasi test | Ya (kecuali `hasil-*.zip`) |
| `models/pothole-baseline.json` | Manifest bobot awal (dibaca `app/p08_run.py`) | Ya |
| `models/pretrained/` | Bobot awal PeterHdd (`best.pt`, `best.onnx`) sebelum fine-tune | Tidak |
| `training/` | Skrip training, evaluasi test, cek ONNX, verifikasi dataset, manifest dataset | Ya (kecuali `runs/`) |
| `training/runs/` | Log mentah Ultralytics per run (179 MB) | Tidak |
| `notebooks/` | Notebook Colab/CPU dari masa pengembangan | Ya |
| `docs/` | Dokumentasi final, dashboard, presentasi, spesifikasi teknis, riwayat | Ya |
| `data/` | Dataset mentah, kurasi, dataset final, video contoh | Tidak (opsional: `data/real_video/`) |
| `_arsip/` | Berkas lama yang tidak dipakai lagi | Tidak |
| `dokumen/` | Slide, skrip pembahasan, dan panduan presentasi (tidak masuk git) | Tidak |
| `AGENTS.md`, `.claude/` | Aturan dan skill untuk agen AI pembantu | Tidak |
| `.venv/`, `.venv-train/`, `.git/`, `.pytest_cache/`, `__pycache__/` | Environment Python, git, cache | Tidak |

## 2. Dokumentasi

| Berkas | Isi |
|---|---|
| [README.md](README.md) | Ringkasan project, alur, status per fitur, model, batasan utama |
| [model.md](model.md) | Dataset, audit kebocoran split, eksperimen, model final, hash, metrik |
| [menjalankan.md](menjalankan.md) | Menjalankan demo di WSL, tes, setup training GPU, reproduksi |
| [batasan.md](batasan.md), [keputusan.md](keputusan.md), langkah-lanjutan.md (hanya lokal) | Batasan, keputusan beserta alasan, saran lanjutan |
| panduan-training-gpu-lokal.md (hanya lokal) | Log setup dan training di GPU laptop |
| desain-ux-admin.md (hanya lokal) | Perombakan UI admin (versi 1 sampai 3) |
| [dashboard-prioritas/](dashboard-prioritas/) | `desain.md`, `rencana-implementasi.md`, `demo.md` |
| presentasi/ (hanya lokal) | Pitch deck `pitching-slide.figcraft`, brief, prompt, gambar slide |
| laporan-draf.md (hanya lokal), ai-use-and-contributions.md (hanya lokal) | Draf laporan, pengungkapan penggunaan AI |
| [teknis/](teknis/) | PRD, arsitektur, kontrak data, keamanan, kebijakan sampling video, catatan verifikasi |
| riwayat-pengembangan/ (hanya lokal) | STATUS, EVIDENCE, PROJECT-MASTER, rencana fase P01 sampai P10, serah terima, audit UI |

## 3. Aplikasi

| Berkas | Fungsi |
|---|---|
| `app/main.py` | Titik masuk FastAPI, rute publik dan admin, media dengan Range (206) |
| `app/onnx_detector.py` | Detector ONNX (env `POTHOLE_ONNX_MODEL_PATH`, verifikasi SHA-256) |
| `app/pilot_onnx.py` | Preprocess dan postprocess YOLOv8 (letterbox, NMS) |
| `app/worker.py`, `app/batch_store.py` | Worker batch tunggal, SQLite |
| `app/video_processing.py`, `app/attempt_publication.py`, `app/private_*` | Sampling frame video, publikasi bukti, penyimpanan privat (fitur POSIX) |
| `app/priority_store.py`, `app/priority_routes.py` | Dashboard prioritas dan verifikasi berkala (tabel `prio_*`) |
| `app/templates/`, `app/static/` | `public.html`, `admin.html`, `pemerintah.html`; `admin.js`, `admin-redesign.css`, `pemerintah.js`, `pemerintah.css`, `public.js`, `app.css` |
| `scripts/demo_real.py` | Menyalakan demo (model bawaan `models/final/best.onnx`) |

## 4. Model, hash, dan hasil

| Lokasi | Isi | SHA-256 |
|---|---|---|
| `models/final/best.onnx` (+ `best.onnx.sha256`) | **Model yang dipakai aplikasi** (ONNX opset 22, input 640x640, tanpa NMS) | `e4e658f3f1b29a197943ce8811b5beadcc05c85083826b7423ec03242fc9a9bf` |
| `models/final/best.pt` | Bobot PyTorch model final | `65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae` |
| `models/final/test-eval.json`, `test-eval.lock` | Hasil evaluasi test (sekali) dan segelnya | jangan diubah atau dihapus |
| `models/final/README.md`, `summary.json`, `results.csv`, `plots/`, `onnx-check.json` | Ringkasan, metrik per epoch, grafik, cek ONNX vs PyTorch | |
| `models/final/hasil-v10-exp1-20261215-195257.zip` | Paket hasil run (duplikat isi folder ini) | `3afe3fa643d0e13262574d6dbbf646d108fae49dbd5873ad9057e335175396dd` |
| `models/pretrained/best.pt`, `best.onnx` | Bobot awal PeterHdd | best.pt `af2ac6ce7bfec72e71643659ac946caf80ced84869e526a60135c457abfbb200` |
| `data/dataset-final.zip` | Dataset final | `6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0` |
| `_arsip/weights/` | Model kandidat lain (pilot Colab, dataset v9, konfigurasi dasar v10) | lihat [model.md](model.md) |

Catatan cek hash: `SHA256SUMS.txt` di `models/final/` memakai akhir baris Windows (CRLF), sehingga `sha256sum -c` di Linux melaporkan "FAILED open or read" padahal bukan ketidakcocokan. Pakai `tr -d '\r' < SHA256SUMS.txt | sha256sum -c -` atau `Get-FileHash` di PowerShell.

## Isi zip pengumpulan

Cara termudah: `python scripts/buat_zip_submission.py` (atau `--tanpa-pt` bila ada batas ukuran; `--daftar` untuk melihat isinya saja). Skrip menyusun zip berisi:

- `README.md`, `requirements.txt`, `pytest.ini`
- `app/`, `scripts/`, `tests/`, `notebooks/`, `docs/`
- `models/final/` (tanpa `hasil-*.zip`) dan `models/pothole-baseline.json`
- `training/*.py`, `training/README.md`, `training/dataset-manifest.json`

Yang sengaja **tidak** ikut: `.venv/`, `.venv-train/`, `.git/`, `.claude/`, `AGENTS.md`, `__pycache__/`, `.pytest_cache/`, `_arsip/`, `data/`, `models/pretrained/`, `training/runs/`. Ukuran isi sebelum dikompres 79 MB (57 MB dengan `--tanpa-pt`); zip-nya tidak jauh lebih kecil karena `best.onnx` (45 MB) dan `best.pt` hampir tidak bisa dikompres.

## 5. Arsip dan usulan pembersihan (belum ada yang dihapus)

Semua isi `_arsip/` tidak diperlukan untuk menjalankan demo atau mereproduksi model final. Penghapusan butuh izin pemilik. Kandidat terbesar:

| Lokasi | Ukuran (catatan 15 Des) | Keterangan |
|---|---|---|
| `_arsip/work/p09-tmp/`, `_arsip/work/ux-admin-20261215/` | sekitar 53 MB dan 48 MB | Snapshot kerja integrasi dan UX |
| `_arsip/work/p08-v10-local/_onnx_transfer/` | sekitar 43 MB | Potongan transfer ONNX; ONNX final ada di `models/final/` |
| `_arsip/work/p08-v9-local/data/`, `_arsip/dist/*/dataset.zip` | ratusan MB | Dataset lama v9 dan sebelumnya |
| `_arsip/dist/Colab-P08-v3` sampai `v6` | masing-masing sekitar 65 MB | Berisi salinan bobot PeterHdd yang sama dengan `models/pretrained/` |
| `.venv-train/` | beberapa GB | Environment training; hapus bila tidak akan melatih lagi |

**Jangan dihapus**: `models/final/` (termasuk `test-eval.lock`), `models/pretrained/`, `data/`, `training/`, `_arsip/work/p08-v10-20261215/` (bukti audit dataset final), `.git/`.

Karena `models/`, `data/`, `training/runs/` dan `_arsip/` tidak masuk git, salin setidaknya `models/final/` dan `data/dataset-final.zip` ke penyimpanan lain sebelum pengumpulan.

## Pemetaan lokasi lama ke baru

Dokumen di `docs/riwayat-pengembangan/`, `docs/teknis/` dan `_arsip/` masih menyebut lokasi lama di dalam teks. Gunakan tabel ini untuk menerjemahkannya. Log lengkap per berkas: `_arsip/rapikan-20261217/log-pemindahan.json`.

| Lokasi lama | Lokasi baru |
|---|---|
| `dataset_1` | `data/dataset_1` |
| `dataset_2` | `data/dataset_2` |
| `dataset_3` | `data/dataset_3` |
| `datasets` | `data/datasets` |
| `real_video` | `data/real_video` |
| `dist/Colab-P08-v10/dataset.zip` | `data/dataset-final.zip` |
| `work/p08-v10-local/data` | `data/dataset-final` |
| `weights/p08-v10-exp1-20261215` | `models/final` |
| `weights/peterhdd` | `models/pretrained` |
| `weights/` (sisanya: `colab-p08-20261214`, `p08-v9-local-20261215`, `p08-v10-local-20261215`) | `_arsip/weights/` (nama subfolder sama) |
| `work/p08-v10-local/train_local.py` | `training/train_baseline.py` |
| `work/p08-v10-local/train_exp1.py` | `training/train_final.py` |
| `work/p08-v10-local/eval_test_once.py` | `training/evaluate_test.py` |
| `work/p08-v10-local/onnx_check_exp1.py` | `training/check_onnx.py` |
| `work/p08-v10-local/verify_data_v10.py` | `training/verify_dataset.py` |
| `work/p08-v10-local/runs` | `training/runs/baseline` |
| `work/p08-v10-local/runs-exp1` | `training/runs/final` |
| `work/p08-v10-local/test-eval-once` | `training/runs/test-eval` |
| `docs/README.md` | `docs/teknis/README.md` |
| `docs/final/README.md` | `docs/README.md` |
| `docs/final/batasan.md` | `docs/batasan.md` |
| `docs/final/keputusan.md` | `docs/keputusan.md` |
| `docs/final/langkah-lanjutan.md` | `docs/langkah-lanjutan.md` |
| `docs/final/menjalankan.md` | `docs/menjalankan.md` |
| `docs/final/model.md` | `docs/model.md` |
| `docs/final/peta-berkas.md` | `docs/peta-berkas.md` |
| `docs/desain-dashboard-prioritas.md` | `docs/dashboard-prioritas/desain.md` |
| `docs/plan-implementasi-dashboard.md` | `docs/dashboard-prioritas/rencana-implementasi.md` |
| `docs/demo-dashboard-prioritas.md` | `docs/dashboard-prioritas/demo.md` |
| `docs/ux-admin-redesign-20261215.md` | `docs/desain-ux-admin.md` |
| `docs/panduan-setup-gpu-lokal.md` | `docs/panduan-training-gpu-lokal.md` |
| `docs/pitch` | `docs/presentasi` |
| `docs/brief-presentasi-kelompok.md` | `docs/presentasi/brief-presentasi-kelompok.md` |
| `docs/materi-kelompok.md` | `docs/presentasi/materi-kelompok.md` |
| `Pitching Slide.figcraft` | `docs/presentasi/pitching-slide.figcraft` |
| `docs/hasil-training-v9-lokal.md` | `docs/riwayat-pengembangan/hasil-training-v9-lokal.md` |
| `README.md` | `docs/riwayat-pengembangan/README-lama.md` |
| `PROJECT-MASTER.md` | `docs/riwayat-pengembangan/PROJECT-MASTER.md` |
| `STATUS.md` | `docs/riwayat-pengembangan/STATUS.md` |
| `EVIDENCE.md` | `docs/riwayat-pengembangan/EVIDENCE.md` |
| `HANDOVER-AGENT-BARU.md` | `docs/riwayat-pengembangan/HANDOVER-AGENT-BARU.md` |
| `PLAN.md` | `docs/riwayat-pengembangan/PLAN.md` |
| `TASKS.md` | `docs/riwayat-pengembangan/TASKS.md` |
| `DATASET_CONTRACT.md` | `docs/riwayat-pengembangan/DATASET_CONTRACT.md` |
| `astra handoff 13 desember 26.md` | `docs/riwayat-pengembangan/astra-handoff-13-desember.md` |
| `plan` | `docs/riwayat-pengembangan/plan` |
| `anti-slop` | `docs/riwayat-pengembangan/anti-slop` |
| `Pitching_Slide.figcraft` | `_arsip/presentasi/Pitching_Slide-kosong.figcraft` |
| `backup-figcraft` | `_arsip/presentasi/backup-figcraft` |
| `yolo26n.pt` | `_arsip/yolo26n.pt` |
| `.hermes` | `_arsip/.hermes` |
| `dist/` (semua paket Colab, kecuali `dataset.zip` final) | `_arsip/dist/` |
| `work/` (semua sisanya, termasuk `p08-v10-20261215/`) | `_arsip/work/` (nama subfolder sama) |
| `requirements-lock.txt` | `requirements.txt` (isi sama) |
| docs/agent-execution-policy.md, astra-to-hermes-handoff.md, catatan-tim-model-colab.md, stage-e-colab-handoff.md | `docs/riwayat-pengembangan/ (nama sama)` |
| docs/ lainnya: PRD.md, ai-and-dataset.md, architecture.md, assessment-source.md, assessment-traceability.md, colab-readiness.md, data-and-state-model.md, dataset-inventory.md, dataset-preparation-status.md, dataset2-review-dry-run.md, dataset2-visual-pilot.md, delivery-workflow.md, demo-lokal.md, development-kit.md, documentation-standard.md, evaluation-acceptance.md, p05-real-video-evidence.md, p08-cpu-smoke.md, p08-portable-baseline.md, p08-real-image-smoke.md, pilot-evaluation-protocol.md, pilot-evaluation-template.json, publication-contract.md, security-and-storage.md, split-candidate-1114.json, split-candidate-1114.md, submission-contract.md, testing-and-acceptance.md, verification, video-sampling-policy.md, workflow-contract.md | `docs/teknis/ (nama sama)` |
| `docs/final/ (kosong setelah isinya dipindah)` | `_arsip/folder-kosong/docs-final/` |
| `_rapikan-tmp/ (cadangan dan log pemindahan)` | `_arsip/rapikan-20261217/` |
