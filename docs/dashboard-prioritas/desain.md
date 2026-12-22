# Desain: Dashboard Prioritas Ruas Jalan dan Verifikasi Berkala

Status: **versi demo sudah diimplementasikan (15 Des 2026)**; dokumen ini tetap menjadi desain target versi lengkap. Rincian apa yang dikerjakan dan bedanya: plan bagian 10. Cara peragaan: [demo-dashboard-prioritas.md](demo.md). Tanggal 15 Desember 2026. Plan eksekusi versi demo: plan-implementasi-dashboard.md (hanya lokal).

> **Revisi 15 Des (masukan pemilik):** istilah "ditangani" dan "diperbaiki" ambigu. Tiga pilihan status sekarang: **Belum ditangani**, **Sedang dikerjakan** (dulu "ditangani", bobot 0,3), dan **Sudah ditangani** (dulu "diperbaiki", selesai, bobot 0). Seluruh dokumen sudah memakai istilah baru.
Dokumen ini menjawab tiga hal yang diminta ditelaah dulu: rumus bobot multifaktor, skema data (status dan riwayat verifikasi), dan cara status "sedang dikerjakan" dan "sudah ditangani" diperhitungkan. Kode aplikasi belum diubah.

---

## 1. Data yang sudah ada dan batasannya

Sumber: `app/batch_store.py` (skema SQLite, `user_version` 11), `app/main.py`, `docs/teknis/data-and-state-model.md`.

| Data | Tabel / kolom | Catatan untuk dashboard |
|---|---|---|
| Laporan | `reports`: `id`, `road_location` (teks bebas, maks. 300), `observed_date`, `received_at`, `selection` (pending/selected/rejected) | **Tidak ada koordinat GPS dan tidak ada ID ruas.** "Jl. Merdeka", "jl merdeka bdg" dan "Jalan Merdeka, Bandung" saat ini dianggap tiga lokasi berbeda. |
| Hasil AI | `current_results` → `attempts` → `detections` (per frame: `frame_index`, `timestamp_ms`, kotak, `confidence`) | Satu kotak = satu deteksi pada satu frame. Lubang yang sama muncul di beberapa frame berturut-turut. |
| Tinjauan admin | `reviews` (`confirmed` / `no_confirmed_finding` / `needs_further_inspection`, riwayat tidak bisa diubah) dan `review_detection_judgments` (`confirmed` / `false_positive` per kotak) | Ini sumber "temuan terkonfirmasi" yang paling jujur. |

**Konsekuensi penting:** belum ada deduplikasi lubang antar frame, dan belum ada pengelompokan laporan per ruas. Jadi dua hal yang diminta dashboard belum bisa dihitung secara jujur dari data sekarang:

1. **"Jumlah pothole"**: menjumlahkan kotak terkonfirmasi akan menghitung satu lubang berkali-kali (satu lubang terlihat di 3 frame = 3). Menjumlahkan antar laporan juga menghitung ganda (dua warga merekam lubang yang sama).
2. **"Per ruas jalan"**: teks lokasi bebas harus dipetakan ke daftar ruas yang baku.

Verifikasi berkala juga meminta konfirmasi **per pothole**, jadi lubang harus menjadi entitas sendiri yang punya status dan riwayat. Ini bukan detail kecil: inilah perubahan data utama yang diusulkan.

### Definisi yang diusulkan

- **Ruas**: entri dalam daftar ruas baku yang dikelola admin (nama, kecamatan, kota, opsional kelas jalan). Setiap laporan dipetakan ke satu ruas oleh admin saat meninjau. Sistem memberi saran dari teks lokasi yang dinormalisasi (huruf kecil, buang "jl."/"jalan", buang tanda baca).
- **Lubang (pothole)**: entitas fisik di satu ruas, dibuat admin dari kotak yang sudah ditandai "Tepat". Admin memilih satu kotak sebagai bukti utama. Bila laporan baru memperlihatkan lubang yang sudah tercatat, admin menautkannya ("sama dengan lubang #12") alih-alih membuat lubang baru.
- **Saran otomatis** agar admin tidak bekerja dari nol: jumlah lubang awal per laporan = jumlah kotak terkonfirmasi pada **frame yang paling banyak kotak terkonfirmasinya**. Angka ini adalah batas bawah yang jujur (lubang di frame yang sama pasti berbeda), bukan jumlah pasti.
- **Laporan yang dihitung**: hanya laporan dengan tinjauan terakhir `confirmed`. `needs_further_inspection` ditampilkan sebagai "menunggu" tetapi tidak masuk skor. `no_confirmed_finding` dan laporan ditolak tidak dihitung.

Dashboard harus menuliskan definisi ini di bawah tabel, misalnya: "Lubang = lubang unik yang dicatat admin dari temuan AI yang sudah dikonfirmasi. Bukan jumlah kotak deteksi."

---

## 2. Rumus prioritas multifaktor

### Prinsip

- **Transparan**: setiap faktor ditampilkan sebagai angka mentah, nilai ternormalisasi, dan kontribusinya ke skor. Pemerintah bisa melihat mengapa ruas A di atas ruas B.
- **Stabil**: skor satu ruas tidak berubah hanya karena ruas lain berubah. Karena itu normalisasi tidak memakai min-max antar ruas, tetapi fungsi jenuh dengan konstanta tetap.
- **Dapat diatur**: bobot dan konstanta disimpan sebagai konfigurasi, bukan ditanam di kode.

### Faktor

Untuk setiap ruas `s` pada waktu `t`:

**F1. Lubang aktif tertimbang (P)**

```
P = Σ (bobot_status lubang)   untuk setiap lubang aktif di ruas s
```

| Status lubang | Bobot | Alasan |
|---|---|---|
| `baru` (belum pernah diverifikasi) | 1,0 | Temuan terkonfirmasi, belum ada tindakan diketahui |
| `belum_ditangani` setelah k siklus berturut-turut | 1,0 + 0,25·k, maks. 1,5 | Masuk kembali ke prioritas dan naik pelan-pelan bila terus diabaikan |
| `sedang_dikerjakan` | 0,3 | Sudah ada tindakan tetapi belum selesai; risiko turun tetapi belum hilang |
| `sudah_ditangani` | 0 (tidak aktif) | Keluar dari hitungan dan dari siklus verifikasi |
| Tidak dijawab sampai tenggat | diperlakukan sebagai `belum_ditangani` | Lihat bagian 4 |

**F2. Frekuensi laporan dengan peluruhan waktu (R)**

```
R = Σ 2^(−umur_laporan_hari / H)     H = 90 hari (half-life)
```

Laporan terbaru bernilai hampir 1, laporan 90 hari lalu bernilai 0,5, laporan 1 tahun lalu sekitar 0,06. Laporan lebih tua dari 365 hari diabaikan. Umur dihitung dari `observed_date` (tanggal rekaman), bukan tanggal unggah.

**F3. Umur masalah (U)**

```
U = jumlah hari sejak lubang aktif tertua di ruas s pertama kali dilaporkan
```

Faktor ini membuat ruas yang lama dibiarkan tidak tenggelam oleh ruas yang baru ramai dilaporkan.

### Normalisasi dan skor

```
n(x; k) = x / (x + k)          nilai 0..1, bernilai 0,5 ketika x = k

Skor = 100 × ( w_P · n(P; 4)  +  w_R · n(R; 2)  +  w_U · n(U; 90) )

Bobot bawaan: w_P = 0,45   w_R = 0,35   w_U = 0,20   (jumlah 1,0)
```

Arti konstanta: 4 lubang aktif setara setengah nilai maksimal faktor lubang, 2 laporan baru setara setengah nilai maksimal faktor laporan, 90 hari setara setengah nilai maksimal faktor umur.

Ruas tanpa lubang aktif (P = 0) tidak masuk daftar prioritas utama, tetapi tetap tampil di tab "Semua ruas".

Faktor yang sengaja **belum** dimasukkan: tingkat keparahan (ukuran kotak di frame tidak setara ukuran fisik lubang karena jarak kamera berbeda), dan kelas jalan (arteri/kolektor/lokal). Kelas jalan bisa ditambah nanti sebagai pengali, misalnya arteri ×1,2, bila pemerintah menyediakan datanya.

### Contoh hitungan

| | Ruas A (Jl. Merdeka) | Ruas B (Jl. Dago) | Ruas C (Jl. Riau) |
|---|---|---|---|
| Laporan (umur hari) | 4 laporan: 10, 25, 40, 100 | 1 laporan: 5 | 2 laporan: 200, 210 |
| R | 0,926+0,825+0,735+0,463 = **2,95** | **0,96** | 0,214+0,198 = **0,41** |
| Lubang aktif | 2× belum_ditangani (1 siklus) = 2×1,25; 1× belum_ditangani (2 siklus) = 1,5; 1× sedang_dikerjakan = 0,3; 1 sudah_ditangani tidak dihitung | 6× baru = 6×1,0 | 4× sedang_dikerjakan = 4×0,3 |
| P | **4,30** | **6,00** | **1,20** |
| U (hari) | 120 | 5 | 210 |
| n(P), n(R), n(U) | 0,518 / 0,596 / 0,571 | 0,600 / 0,325 / 0,053 | 0,231 / 0,171 / 0,700 |
| Skor | 100×(0,45·0,518 + 0,35·0,596 + 0,20·0,571) = **55,6** | **39,4** | **30,4** |
| Peringkat | 1 | 2 | 3 |

Bacaan: B punya lubang terbanyak, tetapi A lebih mendesak karena sering dilaporkan, sudah lama, dan sebagian lubangnya sudah diabaikan dua siklus. C lama tetapi semua lubangnya sedang dikerjakan, jadi turun. Bila pada siklus berikut keempat lubang C dijawab `belum_ditangani`, P C naik menjadi 5,0 dan skornya naik ke sekitar 45, melewati B.

### Pengurutan

Tabel dashboard bisa diurutkan menurut skor (bawaan) atau per faktor: lubang aktif, laporan (90 hari terakhir), umur, jumlah lubang `belum_ditangani`, dan "belum dikonfirmasi pada siklus terakhir".

---

## 3. Cara status "sedang dikerjakan" dan "sudah ditangani" diperhitungkan

Arti tiga pilihan pemerintah (disepakati 15 Des):

- **Sudah ditangani**: perbaikan selesai. Lubang ditutup, keluar dari skor dan dari siklus berikutnya.
- **Sedang dikerjakan**: ada tindakan tetapi belum selesai. Contoh: tambal sementara, dipasang rambu, sudah dijadwalkan atau dalam pengerjaan. Lubang tetap aktif dengan bobot 0,3 dan **tetap ikut siklus berikutnya**, sehingga pemerintah harus menyatakan lagi apakah sudah selesai.
- **Belum ditangani**: tidak ada tindakan. Bobot 1,0 + 0,25 per siklus berturut-turut (maks. 1,5).

Mengapa "sedang dikerjakan" tidak dibuat 0: tambal sementara sering rusak lagi, dan jika bobotnya 0 maka satu jawaban "sedang dikerjakan" bisa menyembunyikan lubang selamanya. Mengapa tidak 1: jawaban pemerintah harus berpengaruh, jika tidak, mereka tidak punya alasan menjawab.

Opsi tambahan (tidak direkomendasikan untuk versi awal): bila "sedang dikerjakan" bertahan 2 siklus berturut-turut, bobot naik ke 0,5.

Laporan baru di ruas yang lubangnya "sudah ditangani": admin membuat lubang baru (atau menautkan ke lubang lama, yang otomatis membuka ulang lubang itu dengan status `baru` dan mencatatnya di riwayat).

---

## 4. Alur verifikasi berkala

### Siklus

1. **Pembuatan siklus otomatis.** Konfigurasi `verification_interval_months` (bawaan 3; pilihan 6 dan 12). Setiap kali aplikasi dibuka atau worker berjalan, sistem memeriksa: bila sudah lewat tanggal mulai siklus berikutnya dan belum ada siklus untuk periode itu, buat siklus. Pembuatan dilakukan di dalam `BEGIN IMMEDIATE` dengan indeks unik pada `period_start`, jadi tidak mungkin terbentuk dua kali. Tidak perlu cron atau Task Scheduler Windows. Untuk demo disediakan tombol admin "Mulai siklus sekarang" dan skrip `scripts/run_verification_cycle.py --now 2027-03-15` untuk mensimulasikan waktu.
2. **Isi siklus**: satu tugas verifikasi untuk setiap lubang aktif (`baru`, `belum_ditangani`, `sedang_dikerjakan`) pada saat siklus dibuat. Lubang yang dibuat setelah siklus dimulai menunggu siklus berikutnya.
3. **Tenggat**: `due_at` = mulai + 30 hari (konfigurasi `verification_response_days`).
4. **Menjawab**: petugas pemerintah membuka halaman verifikasi dan wajib memilih satu dari tiga status untuk setiap lubang. Catatan opsional. Jawaban bisa disimpan sebagian; halaman menunjukkan progres (misalnya 12 dari 30) dan tidak punya tombol "lewati".
5. **Tutup siklus**: saat tenggat lewat, tugas yang belum dijawab ditandai `kedaluwarsa` dan lubangnya diperlakukan sebagai `belum_ditangani` (k bertambah). Di dashboard ruas itu diberi label "Tidak dikonfirmasi pada siklus Mar 2027". Riwayat mencatat sumbernya `kedaluwarsa`, bukan jawaban pemerintah, jadi tidak mengklaim pemerintah menyatakan sesuatu.
6. **Snapshot**: saat siklus ditutup, skor dan faktor setiap ruas disimpan supaya perubahan peringkat antar siklus bisa ditampilkan.

### Siapa melakukan apa

| Peran | Bisa | Tidak bisa |
|---|---|---|
| Admin (peran sekarang) | Memetakan laporan ke ruas, membuat dan menautkan lubang, mengelola daftar ruas, mengatur interval dan bobot, memulai siklus manual | Menjawab verifikasi atas nama pemerintah |
| Petugas pemerintah (peran baru) | Melihat dashboard dan rincian ruas, menjawab verifikasi | Mengubah data laporan, lubang, atau pengaturan |

Auth sekarang hanya punya satu kredensial admin (`app/auth.py`). Peran pemerintah membutuhkan kredensial kedua (misalnya `POTHOLE_GOV_PASSWORD_HASH`) dan kolom `role` di `auth_sessions`.

### Halaman yang dibutuhkan

1. **Dashboard prioritas** (`/pemerintah`): tabel ruas berisi peringkat, nama ruas, kecamatan, skor, lubang aktif (rincian baru/belum/sedang dikerjakan), laporan 90 hari dan total, umur tertua, status siklus terakhir. Bisa diurutkan per kolom dan disaring per kecamatan. Di bawah tabel: definisi lubang dan rumus singkat.
2. **Rincian ruas** (`/pemerintah/ruas/{id}`): uraian skor (faktor × bobot = kontribusi), daftar lubang dengan frame bukti, status, dan riwayat status, serta daftar laporan terkait.
3. **Verifikasi** (`/pemerintah/verifikasi`): siklus aktif, tenggat, progres; kartu per lubang dikelompokkan per ruas (urut skor) dengan frame bukti, status terakhir, tiga tombol status, dan catatan.
4. **Tambahan di halaman admin**, tahap Tinjau: pilih ruas (dengan saran dari teks lokasi, atau "Ruas baru"), lalu "Catat lubang" dari kotak bertanda Tepat, dengan pilihan "Sama dengan lubang yang sudah ada".
5. **Pengaturan admin**: daftar ruas (tambah, ubah nama, gabungkan duplikat), interval siklus, tenggat, bobot dan konstanta.

---

## 5. Skema data yang diusulkan

> Versi demo memakai skema ramping berawalan `prio_` di modul terpisah (lihat plan (hanya lokal) bagian 3). Skema di bawah ini adalah target versi lengkap.

Semua perubahan **menambah** tabel; tabel lama tidak diubah kecuali satu kolom baru di `auth_sessions`. Mengikuti gaya `batch_store.py`: migrasi bertahap dengan `PRAGMA user_version` (11 → 12), dan riwayat dibuat tidak bisa diubah dengan trigger seperti `reviews`.

```sql
-- Ruas baku
CREATE TABLE road_segments (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  district TEXT,                 -- kecamatan
  city TEXT NOT NULL DEFAULT 'Bandung',
  road_class TEXT CHECK(road_class IN ('arteri','kolektor','lokal')),
  merged_into TEXT REFERENCES road_segments(id),   -- bila duplikat digabung
  created_at TEXT NOT NULL
);
CREATE TABLE road_segment_aliases (          -- teks lokasi ternormalisasi -> ruas
  alias_norm TEXT PRIMARY KEY,
  segment_id TEXT NOT NULL REFERENCES road_segments(id)
);
CREATE TABLE report_segments (               -- pemetaan laporan ke ruas (tabel terpisah, reports tidak diubah)
  report_id TEXT PRIMARY KEY REFERENCES reports(id),
  segment_id TEXT NOT NULL REFERENCES road_segments(id),
  assigned_by TEXT NOT NULL,
  assigned_at TEXT NOT NULL
);

-- Lubang fisik
CREATE TABLE potholes (
  id TEXT PRIMARY KEY,
  segment_id TEXT NOT NULL REFERENCES road_segments(id),
  first_report_id TEXT NOT NULL REFERENCES reports(id),
  primary_detection_id TEXT NOT NULL REFERENCES detections(id),  -- frame bukti utama
  location_note TEXT,            -- mis. "depan SD, lajur kiri"
  status TEXT NOT NULL CHECK(status IN ('baru','belum_ditangani','sedang_dikerjakan','sudah_ditangani')),
  unhandled_streak INTEGER NOT NULL DEFAULT 0,  -- k: siklus berturut-turut belum ditangani
  first_seen_at TEXT NOT NULL,   -- observed_date laporan pertama
  status_changed_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE pothole_sightings (             -- laporan/kotak mana saja yang memperlihatkan lubang ini
  pothole_id TEXT NOT NULL REFERENCES potholes(id),
  report_id TEXT NOT NULL REFERENCES reports(id),
  detection_id TEXT REFERENCES detections(id),
  review_id TEXT NOT NULL REFERENCES reviews(id),
  created_at TEXT NOT NULL,
  PRIMARY KEY(pothole_id, report_id)
);

-- Siklus dan tugas verifikasi
CREATE TABLE verification_cycles (
  id TEXT PRIMARY KEY,
  period_start TEXT NOT NULL UNIQUE,         -- menjamin satu siklus per periode
  interval_months INTEGER NOT NULL CHECK(interval_months IN (3,6,12)),
  due_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('open','closed')),
  created_by TEXT NOT NULL,                  -- 'scheduler' atau admin
  created_at TEXT NOT NULL,
  closed_at TEXT
);
CREATE UNIQUE INDEX one_open_cycle ON verification_cycles(state) WHERE state = 'open';
CREATE TABLE verification_tasks (
  id TEXT PRIMARY KEY,
  cycle_id TEXT NOT NULL REFERENCES verification_cycles(id),
  pothole_id TEXT NOT NULL REFERENCES potholes(id),
  status_before TEXT NOT NULL,
  response TEXT CHECK(response IN ('belum_ditangani','sedang_dikerjakan','sudah_ditangani')),
  outcome TEXT NOT NULL DEFAULT 'menunggu' CHECK(outcome IN ('menunggu','dijawab','kedaluwarsa')),
  responded_by TEXT, responded_at TEXT, note TEXT,
  UNIQUE(cycle_id, pothole_id)
);

-- Riwayat status (tidak bisa diubah/dihapus, trigger seperti reviews)
CREATE TABLE pothole_status_history (
  id TEXT PRIMARY KEY,
  pothole_id TEXT NOT NULL REFERENCES potholes(id),
  from_status TEXT,
  to_status TEXT NOT NULL,
  source TEXT NOT NULL CHECK(source IN ('dibuat','verifikasi','kedaluwarsa','dibuka_ulang','admin')),
  task_id TEXT REFERENCES verification_tasks(id),
  actor TEXT NOT NULL,
  at TEXT NOT NULL,
  note TEXT
);

-- Snapshot skor saat siklus ditutup (untuk melihat tren)
CREATE TABLE priority_snapshots (
  cycle_id TEXT NOT NULL REFERENCES verification_cycles(id),
  segment_id TEXT NOT NULL REFERENCES road_segments(id),
  score REAL NOT NULL,
  factors_json TEXT NOT NULL,                -- P, R, U, n(.), bobot yang dipakai
  computed_at TEXT NOT NULL,
  PRIMARY KEY(cycle_id, segment_id)
);

-- Pengaturan (interval, tenggat, bobot, konstanta)
CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Peran
ALTER TABLE auth_sessions ADD COLUMN role TEXT NOT NULL DEFAULT 'admin';
```

Catatan desain:

- `potholes.status` dan `unhandled_streak` adalah salinan ringkas untuk kecepatan baca; kebenarannya ada di `pothole_status_history`. Keduanya ditulis dalam satu transaksi.
- Skor **dihitung saat dibaca** (jumlah data kecil, ratusan lubang), bukan disimpan, supaya perubahan bobot langsung terlihat. Hanya snapshot akhir siklus yang disimpan.
- Semua waktu disimpan UTC, ditampilkan WIB, sesuai konvensi yang sudah ada.

### Migrasi dari data sekarang

1. Migrasi skema v12 hanya menambah tabel dan satu kolom; tidak ada data lama yang diubah atau dihapus.
2. Skrip `scripts/backfill_segments.py --dry-run` mengelompokkan `reports.road_location` yang sudah ada berdasarkan teks ternormalisasi dan menuliskan usulan ruas ke berkas untuk diperiksa admin. Baru setelah disetujui dijalankan tanpa `--dry-run`.
3. Untuk laporan yang tinjauan terakhirnya `confirmed`, skrip mengusulkan lubang dengan aturan batas bawah (frame dengan kotak terkonfirmasi terbanyak). Admin meninjau usulan dan menggabungkan yang ternyata sama.
4. Laporan tanpa pemetaan ruas tetap tampil di admin dengan label "Belum dipetakan ke ruas" dan tidak masuk dashboard.

---

## 6. Perkiraan usaha

### Versi lengkap: sekitar 4 sampai 5 hari kerja

| Bagian | Perkiraan |
|---|---|
| Skema v12, migrasi, trigger riwayat, tes | 0,5–1 hari |
| Admin: pemetaan ruas, catat/tautkan lubang, daftar ruas | 1 hari |
| Perhitungan skor, dashboard, rincian ruas | 1 hari |
| Siklus verifikasi, halaman verifikasi, peran pemerintah | 1–1,5 hari |
| Tes E2E browser, dokumentasi, backfill | 0,5–1 hari |

### Versi minimal yang realistis sebelum demo besok

**Opsi A (rekomendasi): dashboard baca-saja, sekitar 3 sampai 4 jam.**
- Tanpa tabel baru. Ruas = kelompok `road_location` ternormalisasi.
- Lubang per laporan = batas bawah (kotak terkonfirmasi terbanyak dalam satu frame); per ruas = jumlah antar laporan, diberi label jujur "perkiraan, bisa terhitung ganda antar laporan".
- Skor memakai F2 (laporan) dan F3 (umur) penuh, serta F1 dengan semua lubang dianggap `baru`.
- Satu endpoint `GET /admin/priority` dan satu halaman tabel yang bisa diurutkan, memakai login admin yang ada.
- Verifikasi berkala dipresentasikan sebagai desain (dokumen ini), bukan fitur jalan.

**Opsi B: Opsi A + verifikasi manual, sekitar 7 sampai 9 jam.** Tambah tabel `potholes` (otomatis dari batas bawah), `verification_cycles/tasks`, `pothole_status_history`, tombol "Mulai siklus", dan halaman konfirmasi dengan login admin. Berisiko untuk tenggat besok karena menyentuh skema dan alur admin yang sudah lulus E2E.

---

## 7. Keputusan yang perlu diambil

| # | Keputusan | Rekomendasi |
|---|---|---|
| 1 | Arti status | **Diputuskan 15 Des:** Belum ditangani / Sedang dikerjakan (bobot 0,3, tetap ikut siklus) / Sudah ditangani (selesai) |
| 2 | Interval siklus bawaan | 3 bulan, bisa diubah ke 6 atau 12 di pengaturan; tenggat jawaban 30 hari |
| 3 | Lubang yang tidak dijawab sampai tenggat | Dianggap belum ditangani (k bertambah) dengan label "Tidak dikonfirmasi" |
| 4 | Bobot faktor bawaan | Lubang 0,45, laporan 0,35, umur 0,20; half-life laporan 90 hari |
| 5 | Cara menentukan ruas | Daftar ruas baku dikelola admin, laporan dipetakan saat tinjau. Kolom GPS di formulir publik bisa ditambah nanti |
| 6 | Cara menghitung lubang | Lubang unik dicatat admin dari kotak terkonfirmasi, dengan saran batas bawah otomatis. Jangan pakai jumlah kotak |
| 7 | Laporan "perlu pemeriksaan lanjutan" | Tidak masuk skor, ditampilkan sebagai "menunggu" |
| 8 | Akun pemerintah | Peran terpisah; admin tidak bisa menjawab verifikasi atas nama pemerintah |
| 9 | Apakah "sudah ditangani" perlu bukti foto/video | Belum wajib di versi awal; laporan baru di lokasi yang sama membuka ulang lubang |
| 10 | Versi untuk demo besok | Opsi A (dashboard baca-saja), verifikasi dipresentasikan sebagai desain |
