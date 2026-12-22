const reports = [
  { id: 'CONTOH-01', location: 'Jl. Merdeka, Bandung', date: '12 November 2026', status: 'Menunggu tinjauan', detail: 'Belum diproses', evidence: 'Belum ada bukti. Video dan hasil tidak tersedia pada prototipe.' },
  { id: 'CONTOH-02', location: 'Jl. Ahmad Yani, Bandung', date: '10 November 2026', status: 'Menunggu tinjauan', detail: 'Belum diproses', evidence: 'Belum ada bukti. Video dan hasil tidak tersedia pada prototipe.' },
  { id: 'CONTOH-03', location: 'Jl. Asia Afrika, Bandung', date: '8 November 2026', status: 'Contoh selesai', detail: 'Selesai · contoh', evidence: 'Contoh tanpa deteksi. Tidak ada deteksi bukan bukti jalan bebas lubang.' }
];
const inbox = document.querySelector('#inbox');
const detail = document.querySelector('#detail');
const state = document.querySelector('#state');
const selected = new Set();

function navigate() {
  const page = location.hash === '#admin' ? 'admin' : 'public';
  document.querySelectorAll('[data-page]').forEach(el => { el.hidden = el.dataset.page !== page; });
  document.querySelectorAll('[data-page-link]').forEach(el => {
    if (el.dataset.pageLink === page) el.setAttribute('aria-current', 'page');
    else el.removeAttribute('aria-current');
  });
}
function count() {
  document.querySelector('#selection-count').textContent = `${selected.size} laporan dipilih`;
}
function showDetail(report, origin) {
  detail.innerHTML = `<p class="eyebrow">DETAIL / ${report.id}</p><h2>${report.location}</h2><dl><div><dt>Tanggal video</dt><dd>${report.date}</dd></div><div><dt>Status</dt><dd>${report.detail}</dd></div></dl><h3>Bukti dan hasil</h3><p>${report.evidence}</p><p class="hint">Jika tersedia, bukti akan menampilkan frame, waktu, kotak dan confidence. Jumlah kotak bukan jumlah lubang unik.</p><h3>Tinjauan manusia</h3><p>Keputusan: ada dugaan terkonfirmasi, tidak ada dugaan terkonfirmasi, atau perlu pemeriksaan lanjutan. Catatan dan tindak lanjut dicatat manual.</p><button disabled>Catat tinjauan · belum tersedia</button>`;
  detail.insertAdjacentHTML('afterbegin', '<button type="button" class="link-button" data-back>Kembali ke laporan</button>');
  detail.querySelector('[data-back]').addEventListener('click', () => setTimeout(() => origin.focus(), 0));
  detail.focus();
}
function render() {
  selected.clear(); count();
  detail.innerHTML = '<p class="eyebrow">DETAIL / CONTOH</p><h2>Pilih detail laporan</h2><p>Buka salah satu laporan contoh untuk melihat status, bukti, dan tinjauan.</p>';
  const progress = document.querySelector('#progress-content');
  progress.innerHTML = state.value === 'partial' ? '<p><strong>Contoh batch sebagian gagal</strong></p><p>3 video dipilih · 2 selesai · 1 gagal</p><p>Periksa kegagalan per video sebelum tindakan berikutnya. Ini bukan hasil pemrosesan nyata.</p>' : '<p>Belum ada batch contoh untuk tampilan ini.</p>';
  if (state.value === 'empty') { inbox.innerHTML = '<div class="state"><strong>Belum ada laporan.</strong><p>Laporan yang diterima nantinya muncul di sini.</p></div>'; return; }
  if (state.value === 'loading') { inbox.innerHTML = '<div class="state"><strong>Memuat laporan…</strong><p>Simulasi tampilan; tidak ada permintaan jaringan.</p></div>'; return; }
  if (state.value === 'error') { inbox.innerHTML = '<div class="state"><strong>Laporan tidak dapat dimuat.</strong><p>Simulasi kesalahan. Pilih tampilan lain untuk melanjutkan demo.</p></div>'; return; }
  inbox.innerHTML = `<div class="report-list">${reports.map((r, i) => `<article class="report"><label class="select-report"><input type="checkbox" data-select="${i}" aria-label="Pilih ${r.id}"></label><div><span class="report-id">${r.id}</span><h3>${r.location}</h3><p>${r.date} · ${r.status}</p></div><button class="link-button" type="button" data-detail="${i}">Lihat detail <span aria-hidden="true">↗</span></button></article>`).join('')}</div>`;
  inbox.querySelectorAll('[data-select]').forEach(box => box.addEventListener('change', () => { if (box.checked) selected.add(box.dataset.select); else selected.delete(box.dataset.select); count(); }));
  inbox.querySelectorAll('[data-detail]').forEach(button => button.addEventListener('click', () => showDetail(reports[Number(button.dataset.detail)], button)));
}
document.querySelector('#report-form').addEventListener('submit', event => {
  event.preventDefault();
  const receipt = document.querySelector('#receipt');
  receipt.hidden = false;
  receipt.focus();
});
state.addEventListener('change', render);
window.addEventListener('hashchange', navigate);
navigate(); render();
