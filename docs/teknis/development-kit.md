# P08 · Kit pengembangan

## Jalur Colab dengan dua berkas

Jalankan `.venv/bin/python -B -m scripts.colab_bundle dist/Colab-P08` dari checkout dengan induk dist yang sudah ada dan tujuan baru. Pothole.ipynb mengikat digest kit.zip. Setelah transfer disetujui, buka salinan notebook di Colab dan letakkan kit.zip di /content. Jalankan sel pertama pada runtime privat baru. Bandingkan versi dengan requirements-cpu.txt. Notebook tidak menginstal dependensi. Isi mode pada sel data dan referensi izin pada sel terakhir. Tanpa persetujuan yang cocok, sel terakhir melewatkan run.

| Mode | Tambahan di /content |
|---|---|
| baseline | best.onnx dan dataset.zip khusus valid |
| video | best.onnx dan clip.mp4 yang diizinkan |
| train | best.pt dan dataset.zip train/valid setelah gap terukur |
| export | tuned.pt saja |
| compare | tuned.onnx dan dataset.zip khusus valid yang sama dengan baseline |

Jalankan `.venv/bin/python -B -m scripts.colab_data /tmp/daftar-baru` untuk inventaris privat. review.json hanya memuat kandidat. Prioritas 0 dan 1 untuk valid, 2 dan 3 untuk train. Angka genap menunjukkan proxy sumber tersedia. File ini tetap lokal. Untuk menghasilkan dataset.zip, gunakan direktori baru dengan opsi `--decisions FILE --sha256 DIGEST --purpose validation` atau `--purpose development`. Verifikasi keputusan manusia, hak penggunaan, identitas grup dan ledger terkini dahulu. FILE berupa daftar JSON khusus record yang diterima, dengan source_id, image_sha256 dan label_sha256 dari inventaris, decision, group, rights_ref, review_ref, hold dan negative_reviewed sesuai ketentuan di bawah. D2 menggunakan original_split unsplit dan memerlukan origin_ref terverifikasi. Data D2 tetap ditetapkan untuk train sesuai susunan yang sudah ada. Jangan mengirim catatan pribadi sebagai referensi. Simpan dua digest keluaran untuk sel data. Paket development wajib memuat kedua split. Keputusan dry-only lama tidak otomatis berlaku untuk target kering dan berair. Konfigurasi yang tersedia masih usulan sampai runtime disetujui.

## Label yang dikoreksi

`scripts.package_reviewed_candidates` menyiapkan paket dari satu atau beberapa folder kandidat karantina yang memiliki annotation_policy pothole-wet-dry-v1. Setiap folder dan hash manifest diberikan dengan `--candidate FOLDER SHA256`. Argumen berikutnya adalah queue, decisions, reconciliation, output baru, hash queue dan hash decisions. Berkas decisions adalah daftar JSON yang mengikat source_id, candidate_manifest_sha256, image_sha256, label_sha256, decision approved_pothole_complete, annotation_policy, hold false, rights_ref, review_ref, group dan original_split. D2 memerlukan original_split unsplit dan origin_ref, serta tetap berada pada train. Label negatif memerlukan negative_reviewed true.

Perintah ini memeriksa HOLD, hash, split dan grup, serta menggunakan `app.p08_package.materialize` untuk memeriksa pasangan dan membuat dataset.zip. Hash dan referensi tidak membuktikan secara otomatis bahwa orang yang disebut benar-benar menyetujui atau memiliki hak. Catat keputusan dan asal sesungguhnya. Jika pembuatan gagal, jangan gunakan direktori parsial. Kode ini belum memproses kandidat pengguna menjadi dataset training.

## Jalur folder untuk pengembangan lokal

Paket berisi kode tanpa data dan bobot. Pengujian lokal memakai Python 3.11.16, versi di requirements-cpu.txt, FFmpeg dan ffprobe di PATH. Kompatibilitas Colab belum terukur. Jangan menjalankan sel dari notebook yang belum dipercaya. Verifikasi hash notebook terhadap inventaris tepercaya sebelum membuka salinan. Gunakan kernel bersih, folder privat tanpa penulis lain, dan simpan output di luar paket.

## Pembuatan dan verifikasi

Dari root repo WSL, jalankan `.venv/bin/python -m scripts.build_development /tmp/kit-baru` dengan tujuan baru. Catat digest yang dicetak secara terpisah. Jika gagal, jangan gunakan direktori parsial. Untuk pemeriksaan tanpa model, jalankan kedua sel kode notebooks/development.ipynb dari direktori lain. Masukkan folder absolut dan digest, lalu kosongkan permintaan run. Verifikasi ulang sebelum tiap run. Gunakan salinan notebook di luar paket agar autosave tidak mengubah inventaris.

## Data

Hanya setelah ada daftar persetujuan baru dan pemeriksaan sumber, grup, kemiripan visual, hak serta HOLD terkini, panggil `app.p08_package.materialize(source, trusted, destination, reconciliation)` di WSL. Berikan Path reconciliation-verified.json terpin. trusted adalah SHA-256 approved.json dari pihak yang memverifikasi keputusan. Jika ledger berubah, hentikan dan perbarui audit serta pin. Program memeriksa kecocokan hash dengan 62 HOLD. Peninjau tetap harus memeriksa alias ID, sumber, perubahan byte, keputusan lintas ledger dan kemiripan. Jangan membuat persetujuan dari hasil audit UNKNOWN.

approved.json memuat purpose development, class pothole, annotation_policy pothole-wet-dry-v1 dan records. Setiap record menyimpan id alfanumerik unik (boleh garis bawah dan tanda hubung), split train atau valid, original_split train/valid atau unsplit khusus D2, group sumber, review_ref, rights_ref, decision approved_pothole_complete, annotation_policy pothole-wet-dry-v1, hold false, boxes, image, label, image_sha256 dan label_sha256. Gunakan jalur relatif SPLIT/images/ID.jpg dan SPLIT/labels/ID.txt, YOLO kelas 0, koordinat pusat dan ukuran ternormalisasi. Label kosong memerlukan negative_reviewed true. Untuk D2, satu grup konservatif dapat mencakup seluruh sumber D2 yang belum diketahui hubungan perjalanannya. Ini tidak membuktikan sumber lain independen. Pertahankan pemetaan ID ke sumber di ledger privat. Tujuan baru dan induk tepercaya wajib terpisah dari sumber. Bila copy gagal, abaikan .incomplete-* dan ulangi di lokasi baru. Simpan digest release.json hasil copy di luar paket.

## Run yang memerlukan persetujuan

Setiap record juga wajib menyertakan source_id dari manifest asal. Gunakan byte asli, tanpa pengodean ulang. Direktori scratch memuat data privat dan PT. Jangan memindahkan seluruh folder hasil. Batasi pengembalian pada metrik, log yang sudah disunting dan artefak model yang masing-masing diizinkan. Aktifkan pembatasan jaringan runtime sebelum memakai Ultralytics.

Setelah hak, makna kelas, input dan anggaran terverifikasi, operator dapat menyalin paket, data dan model yang diizinkan ke runtime privat. Pisahkan jalur tersebut. Jangan aktifkan Drive bersama. Gunakan JSON dengan output absolut baru dan objek config. Contoh ini sengaja kosong pada bagian otorisasi.

```json
{
  "output": "/content/hasil-01",
  "config": {
    "mode": "baseline", "approved": "", "authorization_ref": "",
    "operator": "", "license_ref": "", "class_ref": "",
    "release_sha256": "", "model": "/content/best.onnx",
    "input": "/content/data", "input_sha256": "",
    "confidence": 0.25, "nms_iou": 0.45, "match_iou": 0.5
  }
}
```

Isi approved sama dengan mode hanya untuk run yang benar-benar disetujui. Referensi adalah catatan manusia, kode tidak mengautentikasi persetujuan. release_sha256 mengikat paket kode. input_sha256 mengikat release.json data atau byte MP4. Jangan letakkan kredensial di konfigurasi. Catat hardware, batas waktu, penggunaan sumber daya, seed dan versi aktual dalam log operator. Terima hasil hanya setelah memeriksa digest complete.json dan setiap file terdaftar. Simpan hasil secara privat. Kegagalan membatalkan run, gunakan direktori baru.

- baseline memakai ONNX PeterHdd terpin, CPU dua thread intra-op, valid saja. Letterbox RGB 640, padding 114, skala 1/255. Pilih cutoff hanya pada valid. Pencocokan satu lawan satu per frame menurut skor menurun. AP memakai 101 titik interpolasi setelah cutoff dan NMS, mAP merata pada IoU 0,50 sampai 0,95 per 0,05. Tanpa GT, AP null. Waktu detector mencakup praproses hingga NMS.
- video memakai satu MP4 H.264 lokal tepercaya per run, dengan domain walking atau dashcam dan trip. Maksimum 100 MB, 60 detik, 1.920 × 1.080, 3.600 frame. Gunakan orientasi tersimpan yang sudah benar. Pilih PTS terdekat tiap dua detik sejak frame pertama, deduplikasi indeks. Tanpa label hasil hanya prediksi. Untuk scoring berlabel gunakan app.pilot_protocol_adapter.evaluate_protocol dengan ekspor anotasi dan frame terverifikasi sesuai protokol proyek. Pisahkan domain dan laporkan frame ambigu. Jangan gunakan kit ini untuk membuka holdout.
- train hanya di Colab setelah gap terukur dan izin baru. Gunakan PT tepercaya terpin, baseline_gap_ref serta colab_approval_ref. Rencana Ultralytics 8.4.7, GPU 0, 5 epoch, batch 4, seed 42, 640 px. Runtime Torch, CUDA dan dependensi ekspor perlu dikunci sebelum izin run. Gunakan sandbox tanpa kredensial, tanpa pemasangan atau download otomatis. Periksa bobot tune/weights/best.pt dan log sebelum ekspor.
- export menggunakan PT hasil training dan izin Colab terpisah, opset 17 CPU. compare memakai ONNX hasil ekspor pada valid. Keduanya membutuhkan training_record_ref, trained_sha256 dan trained_bytes yang diperiksa secara independen. Uji paritas sebelum memilih. Bekukan seluruh konfigurasi sebelum evaluasi terpisah.

Jangan menyimpulkan akurasi, hak distribusi, atau kelayakan dari preflight.
