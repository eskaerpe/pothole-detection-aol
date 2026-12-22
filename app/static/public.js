const form = document.querySelector('#report-form');
const statusBox = document.querySelector('#upload-status');
const errorBox = document.querySelector('#upload-error');
const submitBtn = document.querySelector('#submit-report-btn');

const MAX_UPLOAD_BYTES = 30_000_000;

function showError(message) {
  statusBox.hidden = true;
  errorBox.textContent = '';
  const strong = document.createElement('strong');
  strong.textContent = 'Laporan tidak dapat dikirim';
  const p = document.createElement('p');
  p.textContent = message;
  errorBox.append(strong, p);
  errorBox.hidden = false;
  errorBox.focus();
}

function showReceipt(reportId, roadLocation, observedDate) {
  errorBox.hidden = true;
  statusBox.textContent = '';
  const strong = document.createElement('strong');
  strong.textContent = 'Laporan diterima dan disimpan secara privat';
  const p1 = document.createElement('p');
  p1.textContent = `ID referensi: ${reportId} (${roadLocation}, ${observedDate}).`;
  const p2 = document.createElement('p');
  p2.textContent = 'Tanda terima ini berarti berkas laporan tersimpan untuk ditinjau admin, bukan konfirmasi kerusakan atau hasil pemrosesan AI.';
  statusBox.append(strong, p1, p2);
  statusBox.hidden = false;
  statusBox.focus();
}

function mapUploadError(status, detail) {
  if (status === 413) {
    return 'Ukuran berkas video melebihi batas maksimal 30 MB.';
  }
  if (status === 415) {
    return 'Format video harus berupa MP4 (video/mp4).';
  }
  if (status === 503) {
    return 'Kapasitas atau ruang penyimpanan server sedang penuh. Silakan coba lagi nanti.';
  }
  if (status === 422) {
    return detail
      ? `Validasi server menolak unggahan: ${detail}. Pastikan MP4/H.264 maksimal 60 detik, 1920x1080, lokasi terisi, tanggal valid, dan persetujuan dicentang.`
      : 'Data atau video ditolak validasi server. Pastikan MP4/H.264 maksimal 60 detik dan 1920x1080.';
  }
  return `Terjadi kesalahan saat mengunggah laporan (HTTP ${status}).`;
}

if (form) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const locationInput = form.querySelector('#location');
    const dateInput = form.querySelector('#date');
    const videoInput = form.querySelector('#video');
    const consentInput = form.querySelector('#consent');

    const road = locationInput.value.trim();
    const observed = dateInput.value;
    const file = videoInput.files && videoInput.files[0];

    if (!road || road.length > 300) {
      showError('Isi lokasi ruas jalan antara 1 sampai 300 karakter.');
      locationInput.focus();
      return;
    }
    if (/[^\x20-\xff]/.test(road)) {
      showError('Lokasi ruas jalan hanya mendukung huruf alfabet, angka, dan tanda baca standar (ASCII/Latin-1).');
      locationInput.focus();
      return;
    }
    if (!observed) {
      showError('Pilih tanggal pengambilan video.');
      dateInput.focus();
      return;
    }
    if (!file) {
      showError('Pilih berkas video MP4/H.264 sebelum mengirim laporan.');
      videoInput.focus();
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      showError('Ukuran video melebihi batas 30 MB.');
      videoInput.focus();
      return;
    }
    if (!consentInput.checked) {
      showError('Centang persetujuan penggunaan video untuk analisis.');
      consentInput.focus();
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = 'Mengunggah dan memvalidasi video...';
    errorBox.hidden = true;
    statusBox.textContent = '';
    const loadingStrong = document.createElement('strong');
    loadingStrong.textContent = 'Sedang mengirim berkas ke server...';
    const loadingP = document.createElement('p');
    loadingP.textContent = 'Server memvalidasi kontainer dan codec video. AI tidak dijalankan saat unggah.';
    statusBox.append(loadingStrong, loadingP);
    statusBox.hidden = false;

    try {
      const resp = await fetch('/reports', {
        method: 'POST',
        headers: {
          'X-Road-Location': road,
          'X-Observed-Date': observed,
          'X-Consent': 'true',
          'Content-Type': 'video/mp4',
        },
        body: file,
      });
      let body = null;
      try {
        body = await resp.json();
      } catch (_ignored) {
        body = null;
      }
      if (!resp.ok) {
        showError(mapUploadError(resp.status, body && body.detail));
        return;
      }
      form.reset();
      showReceipt(body.id, road, observed);
    } catch (_err) {
      showError('Koneksi gagal saat mengunggah video. Periksa jaringan dan coba lagi.');
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Kirim laporan';
    }
  });
}
