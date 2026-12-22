# Demo: dashboard prioritas dan verifikasi berkala

Ringkasan fitur, rumus, dan batasannya ada di [desain-dashboard-prioritas.md](desain.md). Halaman ini hanya langkah peragaan.

## Menyalakan

Dari folder repo di WSL:

```
.venv/bin/python scripts/demo_real.py --seed-demo
```

`--seed-demo` menambahkan 6 ruas contoh (bertanda "contoh") dengan satu siklus verifikasi lampau. Aman dijalankan berulang pada folder data yang sama (`--data-dir`); ruas contoh yang sudah ada dilewati. Tanpa opsi ini, dashboard kosong sampai ada laporan yang dikonfirmasi.

Untuk database yang sudah ada: `.venv/bin/python scripts/seed_priority_demo.py --db <jalur>/db.sqlite`.

## Alur peragaan (sekitar 5 menit)

1. Buka `/` lalu unggah satu video jalan dengan lokasi, misalnya "Jl. Asia Afrika, Bandung".
2. Buka `/admin`, masuk, pilih laporan, **Proses dengan AI**, lalu tinjau: tandai kotak yang benar dengan **Tepat** dan simpan sebagai terkonfirmasi.
3. Buka **Dashboard prioritas** (`/dashboard`). Ruas dari video tadi muncul bersama 6 ruas contoh.
   - Ganti urutan lewat kolom "Urutkan menurut" atau klik judul kolom (skor, lubang, laporan, umur, belum ditangani).
   - Klik satu ruas: rincian skor (faktor × bobot = kontribusi), foto bukti lubang, riwayat status.
4. Buka **Verifikasi** (`/verifikasi`) lalu lipat terbuka **Kontrol demo** dan pilih **Mulai siklus sekarang**. Semua lubang aktif muncul untuk dikonfirmasi. Di pemakaian nyata siklus dibuat otomatis setiap 3 bulan (bisa 6 atau 12 bulan di pilihan interval).
5. Jawab beberapa lubang. Contoh: semua lubang Jl. Riau = **Belum ditangani**, satu lubang Jl. Merdeka = **Sudah ditangani**, sebagian lain **Sedang dikerjakan**, dan biarkan sisanya kosong.
6. **Tutup siklus sekarang**: lubang yang tidak dijawab dianggap Belum ditangani dan ruasnya diberi label "Tidak dikonfirmasi".
7. Kembali ke **Dashboard prioritas**: Jl. Riau naik (30,4 → 45,0) melewati Jl. Ir. H. Juanda (39,4 → 41,8), panah peringkat menunjukkan perubahannya.

## Angka awal data contoh

| Ruas | Skor | Lubang aktif |
|---|---|---|
| Jl. Merdeka | 55,6 | 4 (3 belum ditangani, 1 sedang dikerjakan) |
| Jl. Soekarno-Hatta | 47,8 | 3 |
| Jl. Ir. H. Juanda (Dago) | 39,4 | 6 baru |
| Jl. Riau | 30,4 | 4 sedang dikerjakan |
| Jl. Pasteur | 20,4 | 1 |
| Jl. Cihampelas | 1,7 (tidak aktif) | 0, semua sudah ditangani |

Ruas dari video nyata ikut peringkat dan skornya tergantung tanggal rekaman dan jumlah lubang yang dikonfirmasi.

## Hal yang perlu diketahui saat menjelaskan

- Jumlah lubang adalah batas bawah: kotak "Tepat" pada frame dengan kotak terbanyak, bukan jumlah semua kotak deteksi. Lubang yang sama pada dua laporan belum ditautkan, jadi bisa terhitung dua kali.
- Lubang hanya tercatat dari laporan yang tinjauan terakhirnya **terkonfirmasi**. Mengubah tinjauan menjadi "tidak ada temuan" mencabut lubangnya dari dashboard.
- Dashboard dan verifikasi memakai login admin yang sama; belum ada akun pemerintah terpisah.
- Lubang yang tercatat setelah siklus dibuka masuk siklus berikutnya.
