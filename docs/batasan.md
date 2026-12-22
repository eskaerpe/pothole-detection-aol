# Batasan dan keterbatasan (jujur, per 15 Desember 2026)

Setiap butir menyebut bukti atau menyatakan bahwa bukti belum ada. Tingkat: **Tinggi** = memengaruhi kebenaran hasil yang ditampilkan, **Sedang** = membatasi penggunaan nyata, **Rendah** = kerapian atau risiko kecil.

## A. Model dan deteksi

| # | Batasan | Tingkat | Bukti dan catatan |
|---|---|---|---|
| A1 | **Recall rendah**: 0,441 pada test (251 gambar, 370 objek). Artinya sekitar 56% lubang berlabel tidak terdeteksi pada titik operasi evaluasi. mAP50 0,492, mAP50-95 0,286 | Tinggi | `test-eval.json`. Hasil "tidak ada deteksi" bukan bukti jalan bebas lubang (AGENTS.md) |
| A2 | **Performa per video belum diukur.** Metrik di atas per gambar/kotak, bukan "apakah satu lubang terdeteksi di minimal satu frame video". Video demo hanya smoke (video_nelson 3 deteksi, video_wildan 1 deteksi), bukan evaluasi | Tinggi | EVIDENCE.md P09; tidak ada set video berlabel untuk evaluasi akhir |
| A3 | **Precision/recall pada ambang aplikasi 0,25 belum diukur.** Angka P dan R test dilaporkan Ultralytics pada titik operasinya sendiri; ambang 0,25 dipilih sebagai bawaan tanpa tuning (tuning pada test dilarang dan tidak dilakukan) | Sedang | `demo_real.py --conf 0.25` |
| A4 | **Jalur ONNX aplikasi berbeda sedikit dari jalur evaluasi** (pra-proses letterbox persegi PIL vs persegi panjang OpenCV): pada 18 pasang, 1 deteksi tambahan dan selisih skor sampai 0,18. Angka test tidak otomatis berlaku persis untuk aplikasi | Sedang | `onnx-check.json` |
| A5 | **Validasi v9 lama terlalu optimistis** karena kebocoran split pada D3 (222 dari 357 gambar valid dan 123 dari 251 test v9 berbagi rekaman dengan train). Angka v9 (mAP50 0,654) tidak boleh dikutip sebagai performa | Tinggi | `LEAK-AUDIT-v9.md`. v10 memperbaiki, tetapi lihat A6 |
| A6 | **D3 didominasi satu sesi/rekaman**: satu kelompok = 461 gambar, sekitar 42% D3, seluruhnya di train v10. Model bisa condong ke kondisi rekaman itu (dashcam tertentu). Test D3 hanya 128 gambar dari sedikit rekaman, sehingga angka test punya ketidakpastian lebar yang belum dihitung | Sedang | audit dan manifest v10 |
| A7 | Hasil satu seed, satu eksperimen. Kenaikan exp1 atas v10 (mAP50-95 +0,0225 di validasi) belum diuji kestabilannya antar seed. Validasi turun ke test (mAP50 0,594 ke 0,492) | Rendah | `docs/riwayat-pengembangan/README-lama.md` exp1 |
| A8 | Pilot Colab awal (39 gambar, 9 validasi, satu kelompok proxy) tidak mewakili kondisi sebenarnya; hanya catatan sejarah | Rendah | EVIDENCE.md |
| A9 | Satu kelas (`pothole`, kering maupun berisi air). Genangan saja tidak membuktikan pothole. Tidak ada tingkat keparahan, ukuran fisik, atau kelas jalan | Sedang | keputusan target 13 Des |
| A10 | Asal dan lisensi sebagian data D3 belum terbukti (BY-NC-SA 4.0 di halaman Roboflow vs CC BY 4.0 di metadata ekspor lokal). Hak materi sumber belum diverifikasi | Sedang | EVIDENCE.md, `docs/teknis/dataset-inventory.md` |
| A11 | Latensi di laptop pengguna belum diukur; yang tercatat CPU cloud 107 ms/gambar (rata-rata) dan sekitar 7 detik per video demo | Rendah | `onnx-check.json`, EVIDENCE.md |

## B. Video dan sampling

| # | Batasan | Tingkat | Bukti dan catatan |
|---|---|---|---|
| B1 | **Sampling 1 detik dapat melewatkan lubang.** Lubang yang hanya tampak sebagian detik di antara dua sampel tidak pernah diperiksa; cakupan waktu penuh bukan recall deteksi (VS-06) | Tinggi | `docs/teknis/video-sampling-policy.md`. Kebijakan P05 awal 2,0 detik/35 sampel; jalur ONNX memakai 1,0 detik dan maks 65 sampel atas permintaan pemilik |
| B2 | Pilihan 1 detik berbiaya penyimpanan: sampai sekitar 373 MB bukti PPM untuk video 60 detik 1080p; kuota bawaan 1 GB hanya memuat sekitar dua video seperti itu | Sedang | video-sampling-policy.md |
| B3 | Batas masukan: 30 MB, 60 detik, 1920x1080, satu batch aktif, satu worker (satu proses). Tidak untuk banyak pengguna bersamaan | Sedang | AGENTS.md, policy |
| B4 | Interval dan ambang tidak dituning pada data apa pun; belum ada perbandingan 0,5/1/2 detik terhadap deteksi nyata | Sedang | EVIDENCE.md |

## C. Penghitungan lubang dan lokasi

| # | Batasan | Tingkat | Bukti dan catatan |
|---|---|---|---|
| C1 | **Tidak ada deduplikasi lubang** antar frame dalam satu laporan maupun antar laporan. Satu lubang yang terlihat di 3 frame menghasilkan 3 kotak | Tinggi | `docs/dashboard-prioritas/desain.md` bagian 1 |
| C2 | **Jumlah lubang di dashboard adalah batas bawah** dari tinjauan admin: kotak "Tepat" terbanyak pada satu frame. Lubang yang sama pada dua laporan bisa terhitung dua kali; lubang yang tersebar di frame berbeda bisa terhitung kurang | Tinggi | `app/priority_store.py`, `docs/dashboard-prioritas/demo.md` |
| C3 | **Lokasi teks bebas tanpa GPS.** "Jl. Merdeka", "jl merdeka bdg" bisa menjadi ruas berbeda; pemetaan ke ruas memakai normalisasi teks | Tinggi | desain bagian 1 |
| C4 | **Ganti nama/gabung ruas belum ada** (T9 tidak dikerjakan); ruas duplikat karena salah ketik tidak bisa digabung dari UI | Sedang | plan bagian 10 |
| C5 | Lubang hanya tercatat dari laporan yang tinjauan terakhirnya `confirmed`; mengubah tinjauan menjadi "tidak ada temuan" mencabut lubang itu dari dashboard. Lubang yang tercatat setelah siklus dibuka menunggu siklus berikutnya | Rendah | demo-dashboard-prioritas.md |
| C6 | Rumus prioritas adalah desain buatan tim (bobot dan konstanta bawaan, bukan hasil kalibrasi dengan data pemerintah atau pakar). Tingkat keparahan dan kelas jalan sengaja belum dimasukkan | Sedang | desain bagian 2 |

## D. Akses, akun, dan keamanan

| # | Batasan | Tingkat | Bukti dan catatan |
|---|---|---|---|
| D1 | **Login admin tunggal.** Dashboard dan verifikasi memakai login admin yang sama; belum ada akun pemerintah terpisah, peran, atau audit siapa menjawab verifikasi | Sedang | desain bagian 4; `priority_routes.py` |
| D2 | Keamanan sebatas lokal/demo: cookie tidak Secure (`POTHOLE_LOCAL_INSECURE_COOKIE=1`), hanya loopback HTTP. **Bukan produksi**; produksi butuh HTTPS dan tinjauan keamanan terpisah | Sedang | README.md |
| D3 | Tidak ada klaim keamanan produksi; tes keamanan sebatas tes otomatis dan hardening yang tercatat | Sedang | AGENTS.md |

## E. Platform, pengujian, dan operasional

| # | Batasan | Tingkat | Bukti dan catatan |
|---|---|---|---|
| E1 | **Aplikasi hanya berjalan di Linux/WSL**, tidak di Windows asli (fitur POSIX penyimpanan privat); data demo di `/tmp` hilang saat restart | Sedang | [menjalankan.md](menjalankan.md) |
| E2 | **Belum diuji utuh di WSL Python 3.11 pengguna** setelah perubahan 15 Des: halaman admin v3, dashboard, verifikasi, pytest penuh. Yang terkonfirmasi pemilik hanya seek video di demo | Sedang | EVIDENCE.md |
| E3 | Pengujian dilakukan di cloud (Python 3.13). Di cloud 15 tes gagal dan 8 error **hanya karena berkas Colab/notebook/dataset tidak ikut disalin**, bukan cacat aplikasi (identik dengan baseline sebelum perubahan). Untuk membuktikan penuh, jalankan tes di folder repo asli | Rendah | EVIDENCE.md |
| E4 | Tes E2E "409 save handler" peka waktu: 1 dari 4 run gagal, lulus saat diulang | Rendah | EVIDENCE.md v3 |
| E5 | **Data demo/seed bertanda "contoh"**: 6 ruas contoh dengan siklus lampau 60 hari; angka skor di docs/demo (mis. Jl. Merdeka 55,6) berasal dari data contoh, bukan data lapangan, dan tidak boleh disajikan sebagai kondisi jalan nyata | Tinggi | `seed_priority_demo.py`, `norm_key` berawalan `contoh:` |
| E6 | Siklus verifikasi dibuat malas (saat halaman dibuka); tidak ada penjadwal latar. Demo memakai tombol "Mulai/Tutup siklus sekarang" | Rendah | plan bagian 10 |
| E7 | Tes browser permanen untuk dashboard (T10) tidak ada; walkthrough dashboard dilakukan dengan skrip Playwright sekali pakai yang tidak disimpan | Rendah | plan bagian 10 |
| E8 | Tidak ada commit sejak `0c141ba`; riwayat git tidak mencerminkan pekerjaan 15 Des, dan `_arsip/weights/`, `_arsip/dist/` tidak masuk git. Kehilangan folder kerja berarti kehilangan model dan dataset, kecuali dicadangkan | Sedang | `git status`, `.gitignore` |
| E9 | UI admin: Anti-Slop Paket 3 belum dikerjakan; persetujuan visual formal pemilik belum tercatat; HP 390 px dan laptop 1366 px diuji, ukuran lain tidak | Rendah | audit-001, ux-admin docs |
| E10 | Tidak ada dokumen/sistem pemantauan model setelah rilis (drift, umpan balik hasil tinjauan admin belum dipakai untuk melatih ulang) | Rendah | tidak ada pada repo |

## F. Hal yang BUKAN klaim project ini

Tidak ada klaim: akurasi umum di semua jalan/kamera/cuaca; penghitungan lubang unik; tingkat keparahan; lokasi GPS presisi; keputusan atau penjadwalan perbaikan otomatis; keamanan siap produksi; lisensi data bersih.
