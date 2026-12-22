# Keputusan penting dan alasannya

Format: keputusan, alasan, dan sumbernya. "Keputusan pemilik" = dari abay (pemilik project) yang tercatat; "keputusan teknis" = diambil saat pengerjaan dan dicatat.

## Model dan data

1. **Pindah training ke GPU laptop** (15 Des). Kuota Colab T4 habis. Dikerjakan di Windows langsung dengan `.venv-train` terpisah supaya semua library bisa dibuang (disk D tersisa sekitar 10 sampai 20 GB). Sumber: panduan-setup-gpu-lokal.md.
2. **Data test terkunci** sampai model final dipilih; HOLD tetap dikecualikan; tidak menambah dataset baru (keputusan pemilik 14 Des). Alasan: menjaga ukuran akhir tetap jujur.
3. **Mengapa v10**: audit menemukan kebocoran split v9 pada D3 sehingga validasi v9 terlalu optimistis. v10 mengatur ulang split D3 per rekaman tanpa membuang gambar. Sumber: LEAK-AUDIT-v9.md.
4. **Mengapa exp1**: v10 menunjukkan overfit ringan; satu eksperimen dengan augmentasi lebih kuat dan lebih banyak epoch disiapkan dengan aturan keputusan tertulis sebelum training (delta mAP50-95 >= 0,010, mAP50 tidak turun > 0,010). exp1 lolos (+0,0225 dan +0,0215). Hanya satu eksperimen supaya tidak memilih-milih hasil; ini juga alasan kenaikan kecil tidak diklaim berlebihan.
5. **Test dibuka tepat sekali** untuk exp1 (segel `test-eval.lock`), dan angkanya final. Konteks tercatat: tenggat tugas 16 Des dan kebutuhan angka akhir untuk laporan. Setelah itu tidak ada tuning ambang atau model.
6. **Model ONNX CPU** dan bukan PyTorch di aplikasi: tujuan MVP (AGENTS.md dan README) adalah detector ONNX CPU; format ekspor sama dengan ONNX PeterHdd yang sudah dipakai `app/pilot_onnx.py`, dan hash diverifikasi dari berkas `.sha256`.
7. **Target satu kelas, kering maupun berisi air** (keputusan pemilik 13 Des); genangan saja bukan bukti.

## Aplikasi dan alur

8. **Mengapa WSL**: penyimpanan privat memakai fitur POSIX (lihat [menjalankan.md](menjalankan.md)); aplikasi menolak direktori tanpa izin Unix nyata. Memindahkannya ke Windows asli berarti mengganti lapisan penyimpanan itu (penilaian penulis dokumen ini, bukan keputusan tertulis pemilik); port belum direncanakan.
9. **Unggahan publik hanya membuat laporan; inferensi dimulai admin secara eksplisit** lewat batch; satu worker, satu batch aktif. Alasan: kontrol sumber daya CPU dan privasi (AGENTS.md).
10. **Mengapa sampling 1 detik**: kebijakan P05 menyetujui 2,0 detik/35 sampel sebagai amplop sumber daya. Untuk demo model nyata, pemilik meminta lebih rapat agar lubang tidak terlewat; dipilih Option B (1,0 detik, maks 65 sampel) yang masih memuat video 60 detik. Biayanya penyimpanan lebih besar (lihat B2) dan **bukan** jaminan recall. 0,5 detik ditolak karena 746 MB bukti per video 60 detik.
11. **Hasil adalah dugaan yang ditinjau manusia**; tiap kotak Tepat/Salah; riwayat tinjauan tidak bisa diubah. Tidak ada penghitungan lubang unik otomatis.
12. **Redesain UI admin per tahap** (Pilih laporan, Proses AI, Tinjau hasil, Selesai) setelah pemilik menilai v1 (poles gaya) "masih sama"; yang bermasalah alurnya. Pemakaian skill Anti-Slop atas permintaan pemilik, dibatasi ke halaman admin (Paket 1 dan 2); halaman publik dan `app.css` tidak disentuh.

## Dashboard prioritas dan verifikasi

13. **Status lubang** (keputusan pemilik): *Belum ditangani*, *Sedang dikerjakan*, *Sudah ditangani*. Sudah ditangani = selesai, keluar dari skor dan siklus. Sedang dikerjakan = tetap aktif dengan bobot 0,3 dan tetap ikut siklus berikutnya (bobot tidak 0 karena tambal sementara sering rusak lagi dan bisa menyembunyikan lubang selamanya; tidak 1 supaya jawaban pemerintah berpengaruh). Belum ditangani = bobot 1,0 + 0,25 per siklus berturut-turut, maksimum 1,5.
14. **Rumus prioritas** (transparan dan stabil, tanpa min-max antar ruas): `Skor = 100 x (0,45 x n(P;4) + 0,35 x n(R;2) + 0,20 x n(U;90))` dengan `n(x;k) = x/(x+k)`. P = jumlah lubang aktif tertimbang status, R = frekuensi laporan dengan peluruhan 2^(-umur/90 hari) (laporan lebih tua dari 365 hari diabaikan), U = umur lubang aktif tertua dalam hari. Alasan fungsi jenuh: skor satu ruas tidak berubah hanya karena ruas lain berubah. Faktor yang sengaja tidak dimasukkan: tingkat keparahan (ukuran kotak tidak setara ukuran fisik) dan kelas jalan. Bobot dan konstanta adalah pilihan desain, belum dikalibrasi dengan data nyata. Sumber: `docs/dashboard-prioritas/desain.md` bagian 2.
15. **Interval verifikasi bawaan 3 bulan** (pilihan 6 dan 12) dan tenggat jawaban; lubang yang tidak dijawab sampai tenggat dianggap Belum ditangani dan ruasnya diberi label "Tidak dikonfirmasi" (riwayat mencatat sumbernya sebagai kedaluwarsa, bukan klaim pemerintah). Siklus dibuat malas (tanpa cron) agar tidak butuh penjadwal OS.
16. **Skema basis data**: tabel baru berawalan `prio_*` di database yang sama; `user_version` BatchStore tetap 11 (inisialisasi menolak versi di atasnya) dan tabel lama tidak diubah. Penyimpangan lain dari rencana dicatat di plan bagian 10 (mis. snapshot peringkat saat siklus dibuka, kolom `streak_before`, frame bukti dipotong di sekitar kotak).
17. **Lubang tercatat otomatis** dari tinjauan terakhir `confirmed` dengan hitungan batas bawah (kotak Tepat terbanyak pada satu frame). Penautan lubang antar laporan ada di desain lengkap tetapi tidak masuk versi demo (lihat plan-implementasi-dashboard.md).

## Proses

18. **Tidak ada commit/push** pada pekerjaan 15 Des: push butuh otorisasi tersendiri (AGENTS.md) dan commit belum diminta pemilik. Tidak ada penghapusan berkas atas inisiatif sendiri; berkas sementara hanya diusulkan ([peta-berkas.md](peta-berkas.md)).
19. **Aturan bukti**: tidak mengarang metrik; pengujian cloud dan pengujian di mesin pengguna dibedakan; hasil simulasi/fixture tidak disebut bukti AI nyata.
