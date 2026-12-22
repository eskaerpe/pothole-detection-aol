# Model: dari dataset v9 ke v10 sampai exp1 final

Semua angka di bawah diambil dari berkas hasil mentah: `models/final/README.md`, `summary.json`, `test-eval.json`, `onnx-check.json`, dan `_arsip/work/p08-v10-20261215/LEAK-AUDIT-v9.md`. Tidak ada angka yang dihitung ulang dalam dokumen ini.

## 1. Garis waktu singkat

| Tahap | Hasil | Catatan |
|---|---|---|
| Pilot Colab 14 Des (bobot awal PeterHdd, 39 gambar train, 9 gambar valid) | Baseline dan fine-tune 5 epoch sama-sama 0 TP, 1 FP, 7 FN pada 9 frame; pada ambang 0,05 dan 0,001 hanya 1 sampai 2 TP | Validasi hanya satu kelompok proxy video; **tidak** dipakai sebagai klaim akurasi. `_arsip/weights/colab-p08-20261214/` |
| Dataset v8 lalu v9 (14 Des) | v9: 1775 train / 357 valid / 251 test, satu kelas `pothole`; D2 hanya train; data HOLD dikecualikan | `_arsip/dist/Colab-P08-v9/`; v8 digantikan |
| Colab T4 habis; training pindah ke GPU laptop (RTX 5050 8 GB, Windows, `.venv-train`, Python 3.11.9, torch 2.9.1+cu128, ultralytics 8.4.7) | Latih v9 lokal (run `20261215-175030`, 30 epoch, batch 8, seed 42) | Val: P 0,704, R 0,596, mAP50 0,654, mAP50-95 0,331 (baseline PeterHdd mAP50 0,106). `_arsip/weights/p08-v9-local-20261215/` |
| Audit kebocoran split v9 | Ditemukan kebocoran antar split pada D3 (bagian 2) | `_arsip/work/p08-v10-20261215/LEAK-AUDIT-v9.md` |
| Dataset v10 | Split D3 diatur ulang per rekaman | bagian 2 |
| Latih ulang v10 (run `20261215-192511`, ~17 menit) | Val: P 0,677, R 0,572, mAP50 0,572, mAP50-95 0,335 | `_arsip/weights/p08-v10-local-20261215/`; angka val v9 dan v10 **tidak sebanding** (split berbeda) |
| Eksperimen exp1 (run `20261215-195257`) | Val: P 0,677, R 0,589, mAP50 0,594, mAP50-95 0,358; terpilih | bagian 3 |
| Evaluasi test, sekali, 15 Des 20.41 WIB | P 0,731, R 0,441, mAP50 0,492, mAP50-95 0,286 | bagian 4 |
| Ekspor ONNX dan integrasi aplikasi (P09) | `best.onnx` dipakai aplikasi | bagian 5 |

## 2. Audit kebocoran split dan dataset v10

Temuan audit (hanya D3; D1 dan D2 bersih, 0 pasangan near-duplicate lintas split):

- Frame berurutan dari video yang sama, dan salinan Roboflow gambar yang sama (sebagian ter-flip horizontal), berada di train sekaligus valid/test.
- Pengelompokan v9 kurang lengkap: nama `DASH_CAM_...` dan `DASH-CAM-...` adalah video yang sama; nomor frame 1 sampai 2 digit membuat kelompok terpisah; seri sesi `AM_sunny/AM_wet_CI04_...` adalah satu sesi.
- Dengan pengelompokan per rekaman final (nama video dinormalisasi, near-duplicate sadar flip, cek visual 4 putaran): **222 dari 357 gambar valid dan 123 dari 251 gambar test v9 berasal dari rekaman yang juga ada di train**. (Hitungan sementara awal audit: 214 dan 119; angka final yang dipakai di PROJECT-MASTER adalah 222 dan 123.)
- Kelompok terbesar (video DASH-CAM "42 Miles" + `maxresdefault`) = 461 gambar, sekitar 42% dari D3.
- Akibat: val mAP50 v9 (0,654) kemungkinan **terlalu optimistis** pada bagian D3; bagian D1 bersih. Ini alasan v9 tidak dipakai sebagai angka laporan.

Dataset **v10**: `data/dataset-final.zip`, SHA-256 `6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0` (dicek ulang saat menulis dokumen ini: cocok). Berisi 2383 gambar yang sama persis dengan v9 (tidak ada yang dibuang atau ditambah); hanya split D3 yang diatur ulang per rekaman. Train/valid/test = 1775/357/251; D1 tetap, D2 hanya train, D3 = 741/233/128. Rekaman terbesar (461 gambar) berada seluruhnya di train. Verifikasi `_arsip/work/p08-v10-20261215/verify_v10.py` PASS dan 4 cek visual; verifikasi hash per berkas hasil ekstrak (2383 berkas) terhadap `manifest-v10.json` PASS (`training/verify_dataset.py`). Catatan: jumlah kelompok D3 tercatat berbeda di dua dokumen (104 pada audit v9, 75 pada catatan pembangunan v10); angka split di atas tidak terpengaruh.

Konsekuensi jujur: v10 masih tidak sempurna (satu rekaman raksasa di train membuat model condong ke kondisi rekaman itu, dan test D3 hanya 128 gambar dari sedikit rekaman).

## 3. Eksperimen dan alasan memilih exp1

Pembanding v10 (30 epoch, patience 8, mixup 0, scale 0,5, close_mosaic 10). Diagnosis dari `results.csv`: overfit ringan (mAP50 val datar sejak sekitar epoch 16, val box loss turun sampai epoch 20 lalu naik).

Satu eksperimen saja (supaya tidak "mencari-cari" hasil bagus): **exp1** = 60 epoch, patience 15, mixup 0,15, scale 0,7, cos_lr, close_mosaic 15; data, bobot awal, imgsz 640, batch 8, seed 42, optimizer sama dengan v10. Aturan keputusan ditetapkan SEBELUM dilatih: exp1 dipilih hanya jika kenaikan mAP50-95 val >= 0,010 dan mAP50 val tidak turun lebih dari 0,010. Hasil: kenaikan mAP50-95 0,0225 dan mAP50 0,0215, jadi exp1 terpilih. Satu seed saja; selisih di bawah 0,01 dianggap sama, sehingga kenaikan 0,02 pun belum diuji kestabilannya antar seed.

## 4. Metrik final

Pengaturan evaluasi sama untuk validasi dan test: imgsz 640, conf 0,001, IoU 0,6, batch 8 (GPU RTX 5050).

| Split | Gambar | P | R | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|---:|
| Validasi (dipakai memilih model) | 357 | 0,677 | 0,589 | 0,594 | 0,358 |
| **Test final (dibuka satu kali)** | 251 (370 objek) | **0,731** | **0,441** | **0,492** | **0,286** |

Cara membaca dengan jujur:

- **Angka test adalah angka resmi** untuk laporan. Test dibuka sekali, bersegel (`test-eval.lock`), bobot dicek hash sebelum dan sesudah (`65840707...beae`), dan tidak boleh dipakai lagi untuk memilih model atau ambang.
- Turun dari validasi ke test (mAP50 0,594 ke 0,492; recall 0,589 ke 0,441) menunjukkan validasi masih sedikit optimistis untuk data yang belum pernah dilihat; sesuai harapan karena model dipilih pada validasi.
- Precision dan recall dari Ultralytics dilaporkan pada titik operasi yang dipilih Ultralytics sendiri, bukan otomatis pada ambang aplikasi (0,25). **Precision/recall pada ambang 0,25 belum diukur.** mAP tidak bergantung pada ambang tunggal.
- Metrik ini per gambar/kotak pada kumpulan data gambar (frame), **bukan** per video. Performa pada video utuh, atau seberapa sering satu lubang terdeteksi minimal satu kali dalam sebuah video, belum diukur.
- Test berisi D1 dan D3; D3 test hanya 128 gambar dari sedikit rekaman, jadi selang kepercayaan lebar (belum dihitung).

Eksperimen demo pada video nyata (hanya smoke, **bukan evaluasi**): `video_nelson.mp4` 39 sampel 3 deteksi (2 frame), `video_wildan.mp4` 31 sampel 1 deteksi (skor 0,27), sekitar 7 detik per video di CPU cloud.

## 5. Berkas model, hash, dan lokasi

Semua di `models/final/` (folder `_arsip/weights/` tidak masuk git). Semua isi folder adalah salinan; sumber ada di `training/runs/final/20261215-195257/`.

| Berkas | SHA-256 | Keterangan |
|---|---|---|
| `best.pt` | `65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae` | Bobot PyTorch final |
| `best.onnx` | `e4e658f3f1b29a197943ce8811b5beadcc05c85083826b7423ec03242fc9a9bf` | Dipakai aplikasi; opset 22, input `images` [1,3,640,640], output `output0` [1,5,8400], FP32, tanpa NMS, format sama dengan ONNX PeterHdd |
| `hasil-v10-exp1-20261215-195257.zip` | `3afe3fa643d0e13262574d6dbbf646d108fae49dbd5873ad9057e335175396dd` | Paket hasil run |
| `test-eval.json`, `test-eval.lock` | (tercantum di folder) | Hasil dan segel evaluasi test |
| `onnx-check.json`, `results.csv`, `args.yaml`, `data.yaml`, `summary.json`, `plots/`, `SHA256SUMS.txt`, `docs/riwayat-pengembangan/README-lama.md` | | Bukti dan kurva |

Bobot awal (PeterHdd): `models/pretrained/best.pt` / `models/pretrained/best.pt`, SHA-256 `af2ac6ce7bfec72e71643659ac946caf80ced84869e526a60135c457abfbb200`. Model pembanding: `_arsip/weights/p08-v10-local-20261215/best.pt` (SHA-256 diawali `41b5a772`, berakhir `6e31`), `_arsip/weights/p08-v9-local-20261215/best.pt` (`24943e310b13238b4d02df9183a2e403cb55d7dce93e10570d9248496a6f96fc`). Catatan: `summary.json` pada run v9 berisi hash bobot AWAL pada field `expected_hashes`, bukan hash `best.pt` hasil fine-tune.

Konsistensi ONNX vs PyTorch (20 gambar VALIDASI, bukan test; `onnx-check.json`): tensor mentah sama (selisih skor maks 3e-6); dengan pra/pasca-proses aplikasi 19 deteksi ONNX = 19 deteksi PyTorch. Dibanding `predict` Ultralytics ujung ke ujung, 18 dari 18 berpasangan tetapi ada 1 deteksi tambahan dan selisih skor sampai 0,18 pada gambar D1 besar; penyebabnya perbedaan pra-proses (aplikasi: letterbox persegi PIL; Ultralytics: letterbox persegi panjang OpenCV), bukan ekspor. Artinya **angka test (dihitung dengan jalur Ultralytics di PyTorch) tidak identik dengan perilaku jalur ONNX di aplikasi**; ONNX aplikasi belum dievaluasi pada test (dan tidak boleh lagi tanpa membuka test kedua kali). Latensi CPU cloud (4 vCPU): rata-rata 107 ms/gambar, median 112, p95 125; latensi di laptop pengguna belum diukur.

## 6. Lisensi dan asal data (apa adanya)

Halaman Roboflow yang dirujuk pengguna menyebut BY-NC-SA 4.0 untuk Dataset 3, sedangkan metadata ekspor lokal menyebut CC BY 4.0. Pemilik mengizinkan pemakaian untuk training, tetapi hubungan byte ke proyek induk dan hak materi sumber belum terbukti. Dokumen ini tidak menyatakan data bebas lisensi; model sebaiknya diperlakukan sebagai artefak tugas akademik, bukan produk komersial, sampai asal data jelas. Bukti: EVIDENCE.md bagian P08-T01 dan `docs/teknis/dataset-inventory.md`.
