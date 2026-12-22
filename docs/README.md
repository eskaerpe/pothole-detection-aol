# Dokumentasi final project Pothole Detection (keadaan 15 Desember 2026)

Folder ini adalah pintu masuk tunggal untuk memahami keadaan TERBARU project: apa yang sudah jalan, apa yang terbukti, apa yang belum, dan di mana semuanya disimpan. Ditulis dengan prinsip: **klaim performa hanya yang didukung bukti tercatat**; yang belum diuji ditulis "belum diuji", bukan ditebak.

Dokumen lama (STATUS.md, EVIDENCE.md, PROJECT-MASTER.md, rencana fase) tetap ada sebagai catatan kronologis di riwayat-pengembangan/ (hanya lokal), dan spesifikasi teknis lama di [teknis/](teknis/). Bila ada selisih, folder ini dan berkas hasil mentah (`test-eval.json`, `summary.json`) yang dipakai sebagai acuan. Tabel fase di STATUS.md sebagian tertinggal (misalnya masih menulis P09 "BLOCKED"); koreksinya ada di bagian 2 di bawah.

## Isi folder

| Berkas | Isi |
|---|---|
| [README.md](README.md) (ini) | Ringkasan project, arsitektur alur, status per fase/fitur, ringkasan model, batasan utama |
| [model.md](model.md) | Dataset v9 ke v10, audit kebocoran split, eksperimen, model final exp1, hash, metrik validasi dan test, lokasi file |
| [menjalankan.md](menjalankan.md) | Menjalankan demo di WSL (dan mengapa tidak bisa di Windows asli), setup training GPU lokal, cara mereproduksi |
| [batasan.md](batasan.md) | Batasan dan keterbatasan secara jujur, lengkap |
| [keputusan.md](keputusan.md) | Keputusan penting beserta alasannya, termasuk rumus prioritas |
| [peta-berkas.md](peta-berkas.md) | Struktur folder, hash, isi zip pengumpulan, pemetaan lokasi lama ke baru, usulan pembersihan |
| panduan-training-gpu-lokal.md (hanya lokal) | Log setup dan training di GPU laptop |
| desain-ux-admin.md (hanya lokal) | Perombakan UI admin |
| [dashboard-prioritas/](dashboard-prioritas/) | Desain, rencana implementasi, dan alur demo dashboard prioritas |
| presentasi/ (hanya lokal) | Pitch deck dan bahan presentasi |
| [teknis/](teknis/) | Spesifikasi teknis (PRD, arsitektur, kontrak data, keamanan) |
| riwayat-pengembangan/ (hanya lokal) | Catatan kronologis pengembangan |
| langkah-lanjutan.md (hanya lokal) | Langkah lanjutan yang disarankan |

## 1. Ringkasan project dan arsitektur alur

Project tugas AoL BINUS (COMP6468031, AI): aplikasi web yang menerima laporan video kondisi jalan dari publik, mendeteksi dugaan lubang jalan (pothole) dengan model YOLOv8 yang dijalankan sebagai ONNX di CPU, meminta admin meninjau hasilnya, lalu merangkum ruas jalan yang perlu diprioritaskan untuk pemerintah dan mengulang verifikasi status lubang secara berkala. Tumpuan teknis: FastAPI, Jinja2 dengan JavaScript sederhana, SQLite, onnxruntime, Python 3.11 (target pengguna di WSL).

Alur dari ujung ke ujung:

```
Publik unggah video + lokasi (teks) + tanggal rekaman        -> laporan (belum ada inferensi)
  -> Admin masuk (/admin), memilih laporan, menekan "Proses dengan AI"  -> batch
  -> Worker tunggal: ambil frame tiap 1 detik (maks 65 frame/video), deteksi YOLOv8 ONNX CPU (ambang 0,25, NMS 0,45)
  -> Hasil = dugaan lubang (waktu, frame, kotak, skor); bukti frame disimpan privat
  -> Admin meninjau: tiap kotak ditandai Tepat / Salah deteksi, lalu keputusan laporan; riwayat tinjauan tidak bisa diubah
  -> Laporan dengan tinjauan terakhir "terkonfirmasi" mencatat lubang ke ruas jalan otomatis
  -> Dashboard prioritas (/dashboard): ruas diurutkan skor multifaktor
  -> Verifikasi berkala (/verifikasi): siklus per 3 bulan (pilihan 6/12), pemerintah menjawab status tiap lubang -> peringkat berubah
```

Prinsip yang dijaga (dari AGENTS.md dan kontrak): unggahan publik hanya membuat laporan, inferensi hanya dimulai admin secara eksplisit; hasil AI adalah dugaan yang ditinjau manusia; jumlah kotak bukan jumlah lubang unik; tidak ada severity otomatis atau GPS hasil inferensi; media privat di luar rute statis.

## 2. Status terkini per fase dan fitur

| Bagian | Status | Dasar bukti |
|---|---|---|
| P01 sampai P05 (perencanaan, UI prototipe, upload privat, sampling video) | Dikerjakan lebih dulu; amplop sumber daya P05 disetujui 30 Nov 2026. Tidak diaudit ulang di dokumen ini | `docs/teknis/video-sampling-policy.md`, riwayat git |
| P06 worker batch tunggal dan pemulihan | CLOSED_LOCAL | STATUS.md |
| P07 halaman hasil dan review admin | Fungsional dan lolos tes otomatis (E2E browser lulus; 1 dari 4 run sempat gagal di tes balapan 409 yang peka waktu, lulus saat diulang). UI dirombak tiga kali pada 15 Des (v1 gaya, v2 alur per tahap, v3 audit Anti-Slop Paket 1+2). **Persetujuan visual pemilik tertulis (sign-off formal) tidak tercatat**; STATUS masih "VISUAL_PENDING" | `docs/desain-ux-admin.md`, EVIDENCE.md |
| P08 model dan data | Selesai untuk lingkup tugas: dataset v10, model final exp1, evaluasi test dibuka SEKALI. Metrik di [model.md](model.md) | `models/final/` |
| P09 integrasi model ke aplikasi | Selesai: `app/onnx_detector.py`, env `POTHOLE_ONNX_MODEL_PATH`; E2E video contoh lulus di CPU cloud. Pemilik memverifikasi demo di WSL untuk seek video (21:12 WIB, 15 Des). (Tabel di STATUS.md yang menulis "BLOCKED" sudah usang.) | EVIDENCE.md bagian P09 |
| Dashboard prioritas ruas | Diimplementasi sebagai versi demo (T1 sampai T8) | `docs/dashboard-prioritas/desain.md`, `docs/dashboard-prioritas/rencana-implementasi.md` |
| Verifikasi berkala | Diimplementasi sebagai versi demo (siklus dibuat malas saat halaman dibuka, tombol "Kontrol demo") | `docs/dashboard-prioritas/demo.md` |
| Ganti nama ruas (T9), tes browser permanen dashboard (T10) | Belum dikerjakan | plan bagian 10 |
| Anti-Slop Paket 3 (DESIGN.md dan temuan 1, 5, 9, 14, 22, 25) | Belum dikerjakan | `docs/riwayat-pengembangan/anti-slop/audit-001-2026-12-15.md` |
| P10 penyerahan (laporan, presentasi) | Parsial: draf laporan dan brief presentasi ada di `docs/laporan-draf.md`, `docs/presentasi/brief-presentasi-kelompok.md` (isinya tidak ditinjau ulang di sini). Tenggat tugas yang dicatat: 16 Des 2026 | STATUS.md |
| Git | Pekerjaan sampai 22 Des sudah di-commit di lokal, belum di-push | `git log` |

Hasil tes tercatat (di cloud, Python 3.13, bukan di WSL pengguna): pytest 664 lulus, 3 dilewati, 15 gagal + 8 error. Seluruh kegagalan itu baseline yang sama dan hanya pada tes Colab/notebook/dataset karena berkas tersebut tidak ikut disalin ke cloud, bukan cacat aplikasi (disimpulkan dari bukti perbandingan sebelum/sesudah perubahan di EVIDENCE.md). Tes yang sama **belum dijalankan ulang secara utuh di WSL Python 3.11 milik pengguna** setelah perubahan 15 Des.

## 3. Model dalam satu paragraf

Model final: **exp1**, YOLOv8 satu kelas (`pothole`), fine-tune dari bobot PeterHdd pada dataset v10 (split berbasis rekaman, memperbaiki kebocoran split v9). Hasil pada data **test** (251 gambar, 370 objek, dibuka satu kali): Precision 0,731, Recall 0,441, mAP50 0,492, mAP50-95 0,286. Pada validasi: P 0,677, R 0,589, mAP50 0,594, mAP50-95 0,358. Recall test 0,441 berarti model melewatkan lebih dari separuh lubang berlabel di gambar uji; ini batasan terpenting (lihat [batasan.md](batasan.md)). Detail, hash, lokasi: [model.md](model.md).

## 4. Batasan utama (ringkas; lengkap di batasan.md)

1. Recall rendah (0,441 di test); performa per video belum diukur.
2. Sampling 1 detik dapat melewatkan lubang yang hanya terlihat singkat.
3. Tidak ada deduplikasi lubang antar frame maupun antar laporan; jumlah lubang adalah batas bawah dari tinjauan admin dan bisa terhitung ganda untuk lubang sama di dua laporan.
4. Lokasi berupa teks bebas tanpa GPS; ruas jalan dipetakan dari teks, bukan koordinat.
5. Satu login admin; belum ada akun pemerintah; ganti nama ruas belum ada.
6. Validasi v9 lama terlalu optimistis (kebocoran split); data D3 didominasi satu rekaman; data demo/seed bertanda "contoh".
7. Aplikasi hanya berjalan di Linux/WSL; belum diuji utuh di WSL pengguna setelah perubahan terakhir.
8. Asal-lisensi sebagian data D3 belum terbukti; tidak boleh disebut bebas lisensi.

## 5. Cara menjalankan cepat

Di WSL, dari folder repo: `.venv/bin/python scripts/demo_real.py --seed-demo`, lalu buka `http://127.0.0.1:8000/`. Penjelasan, prasyarat dan alasan WSL: [menjalankan.md](menjalankan.md).
