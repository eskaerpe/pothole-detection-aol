'use strict';

const CSRF_STORAGE_KEY = 'ruas_csrf_token';
const STATUS_LABEL = {
  baru: 'Baru',
  belum_ditangani: 'Belum ditangani',
  sedang_dikerjakan: 'Sedang dikerjakan',
  sudah_ditangani: 'Sudah ditangani',
};
const STATUS_PILL = {
  baru: 'pill pill-info',
  belum_ditangani: 'pill pill-err',
  sedang_dikerjakan: 'pill pill-warn',
  sudah_ditangani: 'pill pill-ok',
};
const RESPONSE_HELP = {
  belum_ditangani: 'Belum ada tindakan',
  sedang_dikerjakan: 'Tindakan berjalan, belum selesai',
  sudah_ditangani: 'Perbaikan selesai',
};
const SORT_OPTIONS = [
  ['score', 'Skor prioritas'],
  ['potholes', 'Jumlah lubang aktif'],
  ['reports', 'Jumlah laporan'],
  ['age', 'Umur masalah'],
  ['unhandled', 'Belum ditangani'],
  ['name', 'Nama ruas'],
];
const SOURCE_LABEL = { contoh: 'contoh' };

// Util

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function getCsrfToken() {
  try { return window.sessionStorage.getItem(CSRF_STORAGE_KEY) || ''; } catch (_e) { return ''; }
}

function setCsrfToken(token) {
  try {
    if (token) window.sessionStorage.setItem(CSRF_STORAGE_KEY, token);
    else window.sessionStorage.removeItem(CSRF_STORAGE_KEY);
  } catch (_e) { /* penyimpanan ditolak */ }
}

async function apiJson(url, options = {}) {
  const opts = { credentials: 'same-origin', ...options, headers: { ...(options.headers || {}) } };
  if (opts.method && opts.method !== 'GET') {
    const csrf = getCsrfToken();
    if (csrf) opts.headers['X-CSRF-Token'] = csrf;
    if (opts.body && !opts.headers['Content-Type']) opts.headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(url, opts);
  let data = null;
  const text = resp.status === 204 ? '' : await resp.text();
  if (text) {
    try { data = JSON.parse(text); } catch (_e) { data = { detail: text }; }
  }
  if (resp.status === 401) {
    setCsrfToken('');
    window.location.reload();
    throw new Error('Sesi habis. Silakan masuk ulang.');
  }
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    if (data && data.detail !== undefined && data.detail !== null) {
      detail = Array.isArray(data.detail)
        ? data.detail.map((d) => (d && d.msg ? String(d.msg) : JSON.stringify(d))).join('; ')
        : String(data.detail);
    }
    if (resp.status === 403 && detail.toLowerCase().includes('csrf')) {
      detail = 'Token keamanan tidak cocok. Muat ulang halaman lalu coba lagi.';
    }
    const err = new Error(detail);
    err.status = resp.status;
    throw err;
  }
  return data;
}

function formatDateTime(isoText) {
  if (!isoText) return '-';
  const parsed = new Date(isoText);
  if (Number.isNaN(parsed.getTime())) return isoText;
  return `${new Intl.DateTimeFormat('id-ID', {
    timeZone: 'Asia/Jakarta', year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(parsed)} WIB`;
}

function formatDay(isoText) {
  if (!isoText) return '-';
  const parsed = new Date(isoText);
  if (Number.isNaN(parsed.getTime())) return isoText;
  return new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', year: 'numeric', month: 'short', day: 'numeric' }).format(parsed);
}

function formatDate(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}/.test(value)) return value || '-';
  return new Intl.DateTimeFormat('id-ID', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' })
    .format(new Date(`${value.slice(0, 10)}T00:00:00Z`));
}

function num(value, digits = 1) {
  return Number(value).toLocaleString('id-ID', { minimumFractionDigits: 0, maximumFractionDigits: digits });
}

function showToast(message, tone = 'ok') {
  const region = document.querySelector('#toast-region');
  if (!region || !message) return;
  const toast = el('div', 'toast', message);
  toast.dataset.tone = tone;
  region.appendChild(toast);
  window.setTimeout(() => toast.remove(), tone === 'error' ? 7000 : 3500);
}

function statusPill(status) {
  return el('span', STATUS_PILL[status] || 'pill', STATUS_LABEL[status] || status);
}

function confirmDialog({ title, body, confirmLabel }) {
  return new Promise((resolve) => {
    const dialog = el('dialog', 'gov-dialog');
    dialog.setAttribute('aria-labelledby', 'gov-dialog-title');
    const heading = el('h2', null, title);
    heading.id = 'gov-dialog-title';
    const actions = el('div', 'gov-dialog-actions');
    const cancel = el('button', 'secondary-btn', 'Batal');
    cancel.type = 'button';
    const ok = el('button', null, confirmLabel);
    ok.type = 'button';
    actions.append(cancel, ok);
    dialog.append(heading, el('p', null, body), actions);
    document.body.appendChild(dialog);
    let result = false;
    cancel.addEventListener('click', () => dialog.close());
    ok.addEventListener('click', () => { result = true; dialog.close(); });
    dialog.addEventListener('close', () => { dialog.remove(); resolve(result); });
    dialog.showModal();
    cancel.focus();
  });
}

// Frame bukti (PPM, dipotong di sekitar kotak)

const ppmCache = new Map();
const evidenceQueue = [];
let evidenceActive = 0;

function parsePpmP6(buffer) {
  const bytes = new Uint8Array(buffer);
  let idx = 0;
  function nextToken() {
    while (idx < bytes.length) {
      const ch = bytes[idx];
      if (ch === 35) { while (idx < bytes.length && bytes[idx] !== 10) idx += 1; }
      else if (ch === 32 || ch === 9 || ch === 10 || ch === 13) idx += 1;
      else break;
    }
    const start = idx;
    while (idx < bytes.length) {
      const ch = bytes[idx];
      if (ch === 32 || ch === 9 || ch === 10 || ch === 13 || ch === 35) break;
      idx += 1;
    }
    return new TextDecoder('ascii').decode(bytes.subarray(start, idx));
  }
  const magic = nextToken();
  const width = Number(nextToken());
  const height = Number(nextToken());
  const maxVal = Number(nextToken());
  if (magic !== 'P6' || !Number.isInteger(width) || !Number.isInteger(height) || width <= 0 || height <= 0 || maxVal !== 255) {
    throw new Error('Header PPM tidak valid');
  }
  idx += 1;
  if (bytes.length - idx !== width * height * 3) throw new Error('Ukuran payload RGB tidak cocok');
  return { width, height, rgb: bytes.subarray(idx) };
}

async function loadPpm(url) {
  if (ppmCache.has(url)) return ppmCache.get(url);
  const resp = await fetch(url, { credentials: 'same-origin' });
  if (resp.status === 401) { setCsrfToken(''); window.location.reload(); throw new Error('Sesi habis'); }
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const parsed = parsePpmP6(await resp.arrayBuffer());
  ppmCache.set(url, parsed);
  while (ppmCache.size > 4) ppmCache.delete(ppmCache.keys().next().value);
  return parsed;
}

function drawCrop(canvas, parsed, box) {
  const padX = Math.max(40, (box.x2 - box.x1) * 0.6);
  const padY = Math.max(40, (box.y2 - box.y1) * 0.6);
  const cx1 = Math.max(0, Math.floor(box.x1 - padX));
  const cy1 = Math.max(0, Math.floor(box.y1 - padY));
  const cx2 = Math.min(parsed.width, Math.ceil(box.x2 + padX));
  const cy2 = Math.min(parsed.height, Math.ceil(box.y2 + padY));
  const w = cx2 - cx1;
  const h = cy2 - cy1;
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  const img = ctx.createImageData(w, h);
  for (let y = 0; y < h; y += 1) {
    let src = ((cy1 + y) * parsed.width + cx1) * 3;
    let dst = y * w * 4;
    for (let x = 0; x < w; x += 1, src += 3, dst += 4) {
      img.data[dst] = parsed.rgb[src];
      img.data[dst + 1] = parsed.rgb[src + 1];
      img.data[dst + 2] = parsed.rgb[src + 2];
      img.data[dst + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
  ctx.lineWidth = Math.max(2, Math.round(w / 120));
  ctx.strokeStyle = '#ffd400';
  ctx.strokeRect(box.x1 - cx1, box.y1 - cy1, box.x2 - box.x1, box.y2 - box.y1);
}

function pumpEvidence() {
  while (evidenceActive < 2 && evidenceQueue.length) {
    const job = evidenceQueue.shift();
    evidenceActive += 1;
    loadPpm(job.url)
      .then((parsed) => {
        if (!job.canvas.isConnected) return;
        drawCrop(job.canvas, parsed, job.box);
        job.canvas.dataset.state = 'ready';
        job.status.hidden = true;
      })
      .catch((err) => {
        if (job.status.isConnected) job.status.textContent = `Frame bukti tidak dapat ditampilkan (${err.message})`;
      })
      .finally(() => { evidenceActive -= 1; pumpEvidence(); });
  }
}

let evidenceObserver = null;

function evidenceFigure(url, box, label) {
  const figure = el('figure', 'gov-evidence');
  if (!url || !box) {
    figure.appendChild(el('div', 'gov-evidence-empty', 'Tidak ada frame bukti'));
    return figure;
  }
  const canvas = el('canvas', 'gov-evidence-canvas');
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', `Frame bukti ${label}, lubang ditandai kotak kuning`);
  const status = el('div', 'gov-evidence-status', 'Frame bukti dimuat saat terlihat…');
  figure.append(canvas, status);
  const job = { url, box, canvas, status };
  if ('IntersectionObserver' in window) {
    if (!evidenceObserver) {
      evidenceObserver = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          evidenceObserver.unobserve(entry.target);
          evidenceQueue.push(entry.target.__job);
          pumpEvidence();
        });
      }, { rootMargin: '240px' });
    }
    figure.__job = job;
    evidenceObserver.observe(figure);
  } else {
    evidenceQueue.push(job);
    pumpEvidence();
  }
  return figure;
}

// Bagian bersama

const root = document.querySelector('#pemerintah');
const view = document.body.dataset.view;

function initAuthChrome() {
  const loginForm = document.querySelector('#gov-login-form');
  if (loginForm) {
    const input = document.querySelector('#gov-password');
    const errorBox = document.querySelector('#gov-login-error');
    const button = document.querySelector('#gov-login-btn');
    loginForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (!input.value) {
        errorBox.textContent = 'Masukkan kata sandi.';
        errorBox.hidden = false;
        input.focus();
        return;
      }
      button.disabled = true;
      errorBox.hidden = true;
      try {
        const resp = await fetch('/auth/login', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
          body: JSON.stringify({ password: input.value }),
        });
        const body = await resp.json().catch(() => null);
        if (!resp.ok) {
          errorBox.textContent = resp.status === 429
            ? 'Terlalu banyak percobaan masuk. Tunggu beberapa menit.'
            : (body && body.detail ? String(body.detail) : 'Gagal masuk.');
          errorBox.hidden = false;
          errorBox.focus();
          return;
        }
        setCsrfToken(body.csrf_token);
        window.location.reload();
      } catch (_e) {
        errorBox.textContent = 'Gagal terhubung ke server.';
        errorBox.hidden = false;
      } finally {
        button.disabled = false;
      }
    });
  }
  const logout = document.querySelector('#logout-btn');
  if (logout) {
    logout.addEventListener('click', async () => {
      try { await apiJson('/auth/logout', { method: 'POST' }); } catch (_e) { /* muat ulang tetap */ }
      setCsrfToken('');
      window.location.reload();
    });
  }
}

function errorBox(container, message) {
  let box = container.querySelector('.gov-error');
  if (!box) {
    box = el('div', 'message message-error gov-error');
    box.setAttribute('role', 'alert');
    container.prepend(box);
  }
  box.textContent = message;
  box.hidden = !message;
}

// Dashboard

const dash = { sort: 'score', dir: 'desc', data: null, selectedId: null, detailSeq: 0 };

function rankChange(change) {
  if (change === null || change === undefined) return el('span', 'gov-rank-note', 'baru');
  if (change === 0) return el('span', 'gov-rank-note', 'tetap');
  const up = change > 0;
  const node = el('span', `gov-rank-note ${up ? 'is-up' : 'is-down'}`, `${up ? '▲' : '▼'} ${Math.abs(change)}`);
  node.setAttribute('aria-label', `${up ? 'naik' : 'turun'} ${Math.abs(change)} peringkat sejak siklus terakhir dibuka`);
  return node;
}

function headerCell(label, key, current) {
  const th = el('th');
  th.scope = 'col';
  if (!key) { th.textContent = label; return th; }
  const button = el('button', 'gov-sort', label);
  button.type = 'button';
  button.dataset.sort = key;
  if (current.sort === key) {
    th.setAttribute('aria-sort', current.dir === 'asc' ? 'ascending' : 'descending');
    button.append(el('span', 'gov-sort-arrow', current.dir === 'asc' ? ' ↑' : ' ↓'));
  }
  th.appendChild(button);
  return th;
}

function segmentRow(seg, maxScore) {
  const tr = el('tr', `gov-row${seg.active ? '' : ' is-inactive'}${seg.id === dash.selectedId ? ' is-selected' : ''}`);
  tr.dataset.segment = seg.id;
  const rankCell = el('td');
  rankCell.dataset.label = 'Peringkat';
  rankCell.append(el('span', 'gov-rank', String(seg.rank)), rankChange(seg.rank_change));
  const nameCell = el('td', 'gov-name');
  nameCell.dataset.label = 'Ruas';
  const open = el('button', 'gov-open', seg.name);
  open.type = 'button';
  open.setAttribute('aria-pressed', seg.id === dash.selectedId ? 'true' : 'false');
  nameCell.appendChild(open);
  if (seg.source === 'contoh') nameCell.appendChild(el('span', 'gov-tag', SOURCE_LABEL.contoh));
  if (seg.unconfirmed_last_cycle > 0) {
    nameCell.appendChild(el('span', 'pill pill-warn', `Tidak dikonfirmasi (${seg.unconfirmed_last_cycle})`));
  }
  if (!seg.active) nameCell.appendChild(el('span', 'gov-muted', 'Tidak ada lubang aktif'));
  const scoreCell = el('td');
  scoreCell.dataset.label = 'Skor';
  const bar = el('span', 'gov-bar');
  const fill = el('span');
  fill.style.width = `${Math.max(2, Math.min(100, (seg.score / Math.max(maxScore, 1)) * 100))}%`;
  bar.appendChild(fill);
  scoreCell.append(el('strong', 'gov-score', num(seg.score)), bar);
  const potholeCell = el('td', 'gov-num');
  potholeCell.dataset.label = 'Lubang aktif';
  potholeCell.textContent = String(seg.potholes.aktif);
  const unhandledCell = el('td', 'gov-num');
  unhandledCell.dataset.label = 'Belum ditangani';
  unhandledCell.textContent = String(seg.potholes.belum_ditangani);
  const reportCell = el('td', 'gov-num');
  reportCell.dataset.label = 'Laporan';
  reportCell.append(`${seg.reports.last_90_days}`, el('span', 'gov-muted', ` / ${seg.reports.counted} total`));
  const ageCell = el('td', 'gov-num');
  ageCell.dataset.label = 'Umur tertua';
  ageCell.textContent = seg.active ? `${seg.oldest_days} hari` : '-';
  tr.append(rankCell, nameCell, scoreCell, potholeCell, unhandledCell, reportCell, ageCell);
  return tr;
}

function renderDashboard() {
  const data = dash.data;
  root.textContent = '';
  const head = el('div', 'gov-head');
  const title = el('div');
  title.append(el('h1', null, 'Prioritas perbaikan jalan'),
    el('p', 'hint', 'Ruas diurutkan dari yang paling mendesak. Klik satu ruas untuk melihat alasan skornya.'));
  const tools = el('div', 'gov-tools');
  const label = el('label', null, 'Urutkan menurut');
  label.htmlFor = 'gov-sort-select';
  const select = el('select');
  select.id = 'gov-sort-select';
  SORT_OPTIONS.forEach(([value, text]) => {
    const option = el('option', null, text);
    option.value = value;
    option.selected = value === dash.sort;
    select.appendChild(option);
  });
  const dirButton = el('button', 'secondary-btn', dash.dir === 'desc' ? 'Terbesar dulu ↓' : 'Terkecil dulu ↑');
  dirButton.type = 'button';
  dirButton.id = 'gov-dir-btn';
  const reload = el('button', 'secondary-btn', 'Muat ulang');
  reload.type = 'button';
  reload.id = 'gov-reload-btn';
  tools.append(label, select, dirButton, reload);
  head.append(title, tools);

  const summary = el('p', 'gov-summary');
  const s = data.summary;
  summary.append(`${s.segments_active} ruas punya lubang aktif · ${s.potholes_active} lubang aktif · `);
  if (data.cycle) {
    summary.append(`Verifikasi berjalan sampai ${formatDay(data.cycle.due_at)} (${data.cycle.progress.dijawab} dari ${data.cycle.progress.total} dijawab). `);
  } else {
    summary.append(data.next_cycle_at ? `Verifikasi berikutnya ${formatDay(data.next_cycle_at)}. ` : 'Belum ada jadwal verifikasi. ');
  }
  const link = el('a', null, 'Buka halaman verifikasi');
  link.href = '/verifikasi';
  summary.appendChild(link);

  const layout = el('div', 'gov-layout');
  const tablePanel = el('section', 'panel gov-table-panel');
  tablePanel.setAttribute('aria-label', 'Daftar ruas menurut prioritas');
  if (!data.segments.length) {
    tablePanel.appendChild(el('p', 'state', 'Belum ada ruas. Ruas muncul setelah admin meninjau laporan dan mengonfirmasi lubang.'));
  } else {
    const table = el('table', 'gov-table');
    const caption = el('caption', 'visually-hidden', 'Ruas jalan menurut prioritas perbaikan');
    const thead = el('thead');
    const hr = el('tr');
    hr.append(headerCell('Peringkat'), headerCell('Ruas', 'name', dash), headerCell('Skor', 'score', dash),
      headerCell('Lubang aktif', 'potholes', dash), headerCell('Belum ditangani', 'unhandled', dash),
      headerCell('Laporan (90 hari)', 'reports', dash), headerCell('Umur tertua', 'age', dash));
    thead.appendChild(hr);
    const tbody = el('tbody');
    const maxScore = Math.max(...data.segments.map((x) => x.score), 1);
    data.segments.forEach((seg) => tbody.appendChild(segmentRow(seg, maxScore)));
    table.append(caption, thead, tbody);
    tablePanel.appendChild(table);
  }
  const detail = el('aside', 'panel gov-detail');
  detail.id = 'gov-detail';
  detail.tabIndex = -1;
  detail.setAttribute('aria-label', 'Rincian ruas');
  detail.appendChild(el('p', 'hint', 'Pilih satu ruas untuk melihat rincian skor dan lubangnya.'));
  layout.append(tablePanel, detail);

  const note = el('section', 'panel gov-formula');
  note.append(el('h2', null, 'Cara membaca skor'), el('p', null, data.formula.text), el('p', 'hint', data.formula.definition));

  root.append(head, summary, layout, note);
  select.addEventListener('change', () => { dash.sort = select.value; dash.dir = dash.sort === 'name' ? 'asc' : 'desc'; loadDashboard(); });
  dirButton.addEventListener('click', () => { dash.dir = dash.dir === 'desc' ? 'asc' : 'desc'; loadDashboard(); });
  reload.addEventListener('click', () => loadDashboard(true));
  root.querySelectorAll('.gov-sort').forEach((button) => {
    button.addEventListener('click', () => {
      const key = button.dataset.sort;
      if (dash.sort === key) dash.dir = dash.dir === 'desc' ? 'asc' : 'desc';
      else { dash.sort = key; dash.dir = key === 'name' ? 'asc' : 'desc'; }
      loadDashboard();
    });
  });
  root.querySelectorAll('.gov-row').forEach((row) => {
    row.addEventListener('click', () => selectSegment(row.dataset.segment, true));
  });
  if (dash.selectedId && data.segments.some((x) => x.id === dash.selectedId)) {
    loadDetail(dash.selectedId, false);
  }
}

function factorRow(label, raw, scaled, weight, contrib) {
  const tr = el('tr');
  tr.append(el('th', null, label), el('td', null, raw), el('td', null, scaled), el('td', null, weight), el('td', 'gov-contrib', contrib));
  tr.firstChild.scope = 'row';
  return tr;
}

function renderDetail(detail) {
  const panel = document.querySelector('#gov-detail');
  if (!panel) return;
  panel.textContent = '';
  const seg = detail.segment;
  const f = seg.factors;
  const w = detail.formula.weights;
  panel.append(el('h2', null, seg.name), el('p', 'hint',
    `Peringkat ${seg.rank} · skor ${num(seg.score)}${seg.source === 'contoh' ? ' · data contoh' : ''}`));
  const table = el('table', 'gov-factors');
  const thead = el('thead');
  const hr = el('tr');
  ['Faktor', 'Nilai', 'Skala 0–1', 'Bobot', 'Kontribusi'].forEach((t) => { const th = el('th', null, t); th.scope = 'col'; hr.appendChild(th); });
  thead.appendChild(hr);
  const tbody = el('tbody');
  tbody.append(
    factorRow('Lubang aktif', num(f.P, 2), num(f.nP, 3), num(w.P, 2), num(f.contrib_P)),
    factorRow('Laporan', num(f.R, 2), num(f.nR, 3), num(w.R, 2), num(f.contrib_R)),
    factorRow('Umur masalah', `${f.U} hari`, num(f.nU, 3), num(w.U, 2), num(f.contrib_U)),
  );
  const tfoot = el('tfoot');
  const total = el('tr');
  const totalLabel = el('th', null, 'Skor');
  totalLabel.colSpan = 4;
  total.append(totalLabel, el('td', 'gov-contrib', num(seg.score)));
  tfoot.appendChild(total);
  table.append(thead, tbody, tfoot);
  panel.appendChild(table);

  panel.appendChild(el('h3', null, `Lubang (${detail.potholes.length})`));
  if (!detail.potholes.length) panel.appendChild(el('p', 'hint', 'Belum ada lubang tercatat.'));
  const list = el('ul', 'gov-pothole-list');
  detail.potholes.forEach((p) => {
    const item = el('li', 'gov-pothole');
    const info = el('div', 'gov-pothole-info');
    const line = el('div', 'gov-pothole-line');
    line.append(el('strong', null, p.label), statusPill(p.status));
    info.appendChild(line);
    const meta = [`Pertama terlihat ${formatDate(p.first_seen_at)}`];
    if (p.unhandled_streak > 0) meta.push(`belum ditangani ${p.unhandled_streak} siklus berturut-turut`);
    info.appendChild(el('p', 'hint', meta.join(' · ')));
    if (p.history.length > 1) {
      const details = el('details', 'gov-history');
      details.appendChild(el('summary', null, `Riwayat status (${p.history.length})`));
      const ol = el('ol');
      p.history.forEach((h) => {
        const from = h.from ? STATUS_LABEL[h.from] : 'dicatat';
        ol.appendChild(el('li', null, `${formatDay(h.at)}: ${from} → ${STATUS_LABEL[h.to]} (${h.source})${h.note ? ` — ${h.note}` : ''}`));
      });
      details.appendChild(ol);
      info.appendChild(details);
    }
    item.append(evidenceFigure(p.evidence_url, p.box, p.label), info);
    list.appendChild(item);
  });
  panel.appendChild(list);

  panel.appendChild(el('h3', null, `Laporan (${detail.reports.length})`));
  const reports = el('ul', 'gov-report-list');
  detail.reports.forEach((r) => {
    reports.appendChild(el('li', null,
      `${formatDate(r.observed_date)} · ${r.counted ? 'dihitung' : 'tidak dihitung (belum dikonfirmasi admin)'}${r.source === 'contoh' ? ' · contoh' : ''}`));
  });
  panel.appendChild(reports);
}

async function loadDetail(segmentId, focus) {
  const seq = ++dash.detailSeq;
  const panel = document.querySelector('#gov-detail');
  if (panel && focus) panel.textContent = 'Memuat rincian…';
  try {
    const detail = await apiJson(`/admin/priority/segments/${encodeURIComponent(segmentId)}`);
    if (seq !== dash.detailSeq) return;
    renderDetail(detail);
    if (focus) {
      const target = document.querySelector('#gov-detail');
      if (target) { target.focus({ preventScroll: true }); target.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
    }
  } catch (err) {
    if (seq === dash.detailSeq && panel) panel.textContent = `Gagal memuat rincian: ${err.message}`;
  }
}

function selectSegment(segmentId, focus) {
  dash.selectedId = segmentId;
  document.querySelectorAll('.gov-row').forEach((row) => {
    const on = row.dataset.segment === segmentId;
    row.classList.toggle('is-selected', on);
    const button = row.querySelector('.gov-open');
    if (button) button.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  loadDetail(segmentId, focus);
}

async function loadDashboard(manual = false) {
  try {
    const params = new URLSearchParams({ sort: dash.sort, dir: dash.dir });
    dash.data = await apiJson(`/admin/priority?${params}`);
    const hadFocus = document.activeElement && document.activeElement.id;
    renderDashboard();
    if (hadFocus) { const again = document.getElementById(hadFocus); if (again) again.focus(); }
    if (!dash.selectedId && dash.data.segments.length && window.matchMedia('(min-width: 1100px)').matches) {
      selectSegment(dash.data.segments[0].id, false);
    }
    if (manual) showToast('Data diperbarui');
  } catch (err) {
    root.textContent = '';
    errorBox(root, `Gagal memuat dashboard: ${err.message}`);
  }
}

// Verifikasi

const ver = { data: null };

function taskCard(task) {
  const card = el('article', `gov-task${task.outcome === 'dijawab' ? ' is-answered' : ''}`);
  card.dataset.task = task.task_id;
  const info = el('div', 'gov-task-info');
  const line = el('div', 'gov-pothole-line');
  line.append(el('strong', null, task.pothole.label), el('span', 'gov-muted', 'Status sebelumnya:'), statusPill(task.status_before));
  if (task.pothole.source === 'contoh') line.appendChild(el('span', 'gov-tag', 'contoh'));
  info.appendChild(line);
  info.appendChild(el('p', 'hint', `Pertama terlihat ${formatDate(task.pothole.first_seen_at)}`));

  const group = el('fieldset', 'gov-choices');
  const legend = el('legend', 'visually-hidden', `Status terbaru untuk ${task.pothole.label}`);
  group.appendChild(legend);
  ['belum_ditangani', 'sedang_dikerjakan', 'sudah_ditangani'].forEach((value) => {
    const label = el('label', `gov-choice gov-choice-${value}`);
    const input = el('input');
    input.type = 'radio';
    input.name = `task-${task.task_id}`;
    input.value = value;
    input.checked = task.response === value;
    const body = el('span', 'gov-choice-body');
    body.append(el('strong', null, STATUS_LABEL[value]), el('small', null, RESPONSE_HELP[value]));
    label.append(input, body);
    input.addEventListener('change', () => submitAnswer(task, value, card));
    group.appendChild(label);
  });
  const noteLabel = el('label', 'gov-note-label', 'Catatan (opsional)');
  const note = el('input');
  note.type = 'text';
  note.maxLength = 500;
  note.value = task.note || '';
  note.id = `note-${task.task_id}`;
  noteLabel.htmlFor = note.id;
  note.addEventListener('change', () => { if (task.response) submitAnswer(task, task.response, card, note.value); });
  const state = el('p', 'gov-task-state');
  state.setAttribute('aria-live', 'polite');
  if (task.outcome === 'dijawab') state.textContent = 'Tersimpan';
  info.append(group, noteLabel, note, state);
  card.append(evidenceFigure(task.evidence_url, task.box, task.pothole.label), info);
  card.__note = note;
  return card;
}

async function submitAnswer(task, response, card, noteOverride) {
  const note = noteOverride !== undefined ? noteOverride : (card.__note ? card.__note.value : '');
  const state = card.querySelector('.gov-task-state');
  state.textContent = 'Menyimpan…';
  try {
    await apiJson(`/admin/verification/tasks/${encodeURIComponent(task.task_id)}`, {
      method: 'POST', body: JSON.stringify({ response, note: note || null }),
    });
    task.response = response;
    task.outcome = 'dijawab';
    task.note = note || null;
    card.classList.add('is-answered');
    state.textContent = 'Tersimpan';
    updateProgress();
  } catch (err) {
    state.textContent = `Gagal menyimpan: ${err.message}`;
    showToast(err.message, 'error');
    if (err.status === 409) loadVerification();
  }
}

function updateProgress() {
  const cycle = ver.data && ver.data.cycle;
  if (!cycle) return;
  const all = ver.data.groups.flatMap((g) => g.tasks);
  const answered = all.filter((t) => t.outcome === 'dijawab').length;
  const label = document.querySelector('#gov-progress-label');
  const fill = document.querySelector('#gov-progress-fill');
  const bar = document.querySelector('#gov-progress');
  if (label) label.textContent = `${answered} dari ${all.length} lubang sudah dijawab`;
  if (fill) fill.style.width = `${all.length ? (answered / all.length) * 100 : 0}%`;
  if (bar) { bar.setAttribute('aria-valuenow', String(answered)); bar.setAttribute('aria-valuemax', String(all.length)); }
}

function renderVerification() {
  const data = ver.data;
  root.textContent = '';
  const head = el('div', 'gov-head');
  const title = el('div');
  title.append(el('h1', null, 'Verifikasi berkala'),
    el('p', 'hint', 'Setiap siklus, pilih status terbaru untuk setiap lubang. Jawaban Anda langsung memengaruhi urutan prioritas.'));
  head.appendChild(title);
  root.appendChild(head);

  const cyclePanel = el('section', 'panel gov-cycle');
  cyclePanel.setAttribute('aria-labelledby', 'gov-cycle-heading');
  const heading = el('h2', null, data.cycle ? 'Siklus verifikasi sedang berjalan' : 'Tidak ada siklus yang sedang berjalan');
  heading.id = 'gov-cycle-heading';
  cyclePanel.appendChild(heading);
  if (data.cycle) {
    const all = data.groups.flatMap((g) => g.tasks);
    const answered = all.filter((t) => t.outcome === 'dijawab').length;
    cyclePanel.appendChild(el('p', null,
      `Dibuka ${formatDay(data.cycle.period_start)}${data.cycle.trigger === 'manual' ? ' (dimulai manual)' : ''}. Jawab sebelum ${formatDateTime(data.cycle.due_at)}. Lubang yang tidak dijawab dianggap Belum ditangani dan ditandai "Tidak dikonfirmasi".`));
    const bar = el('div', 'gov-progress');
    bar.id = 'gov-progress';
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-label', 'Progres verifikasi');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuenow', String(answered));
    bar.setAttribute('aria-valuemax', String(all.length));
    const fill = el('span');
    fill.id = 'gov-progress-fill';
    fill.style.width = `${all.length ? (answered / all.length) * 100 : 0}%`;
    bar.appendChild(fill);
    const label = el('p', 'gov-progress-label', `${answered} dari ${all.length} lubang sudah dijawab`);
    label.id = 'gov-progress-label';
    cyclePanel.append(bar, label);
    if (data.pending_new > 0) {
      cyclePanel.appendChild(el('p', 'hint', `${data.pending_new} lubang baru tercatat setelah siklus dibuka dan masuk siklus berikutnya.`));
    }
  } else {
    cyclePanel.appendChild(el('p', null, data.next_cycle_at
      ? `Siklus berikutnya dibuka otomatis ${formatDay(data.next_cycle_at)}. Setiap lubang aktif akan muncul di halaman ini untuk dikonfirmasi.`
      : 'Siklus pertama dibuat otomatis setelah ada lubang yang tercatat dan interval berlalu.'));
  }
  const intervalRow = el('div', 'gov-interval');
  const intervalLabel = el('label', null, 'Pengecekan otomatis setiap');
  intervalLabel.htmlFor = 'gov-interval-select';
  const intervalSelect = el('select');
  intervalSelect.id = 'gov-interval-select';
  [3, 6, 12].forEach((m) => {
    const option = el('option', null, m === 12 ? '12 bulan (1 tahun)' : `${m} bulan`);
    option.value = String(m);
    option.selected = data.settings.interval_months === m;
    intervalSelect.appendChild(option);
  });
  intervalRow.append(intervalLabel, intervalSelect, el('span', 'hint', 'Berlaku mulai siklus berikutnya.'));
  cyclePanel.appendChild(intervalRow);
  intervalSelect.addEventListener('change', async () => {
    try {
      await apiJson('/admin/verification/settings', { method: 'POST', body: JSON.stringify({ interval_months: Number(intervalSelect.value) }) });
      showToast('Interval disimpan');
    } catch (err) { showToast(err.message, 'error'); }
  });
  root.appendChild(cyclePanel);

  if (data.cycle && !data.groups.length) {
    root.appendChild(el('p', 'state', 'Tidak ada lubang yang perlu dikonfirmasi pada siklus ini.'));
  }
  data.groups.forEach((group) => {
    const section = el('section', 'panel gov-group');
    const h = el('h2', null, group.segment.name);
    const sub = el('p', 'hint', `Peringkat ${group.segment.rank} · skor ${num(group.segment.score)} · ${group.tasks.length} lubang`);
    section.append(h, sub);
    group.tasks.forEach((task) => section.appendChild(taskCard(task)));
    root.appendChild(section);
  });

  const demo = el('details', 'panel gov-demo');
  demo.appendChild(el('summary', null, 'Kontrol demo'));
  demo.appendChild(el('p', 'hint', 'Untuk peragaan saja, supaya tidak perlu menunggu interval berlalu. Pada pemakaian normal siklus dibuka dan ditutup otomatis.'));
  const row = el('div', 'gov-demo-actions');
  const start = el('button', null, 'Mulai siklus sekarang');
  start.type = 'button';
  const close = el('button', 'secondary-btn', 'Tutup siklus sekarang (anggap tenggat lewat)');
  close.type = 'button';
  close.disabled = !data.cycle;
  row.append(start, close);
  demo.appendChild(row);
  root.appendChild(demo);
  start.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: 'Mulai siklus verifikasi sekarang?',
      body: data.cycle
        ? 'Siklus yang sedang berjalan akan ditutup dulu. Lubang yang belum dijawab dianggap Belum ditangani.'
        : 'Semua lubang aktif akan muncul di halaman ini untuk dikonfirmasi.',
      confirmLabel: 'Mulai siklus',
    });
    if (!ok) return;
    try { await apiJson('/admin/verification/run-now', { method: 'POST' }); showToast('Siklus dimulai'); loadVerification(); }
    catch (err) { showToast(err.message, 'error'); }
  });
  close.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: 'Tutup siklus sekarang?',
      body: 'Lubang yang belum dijawab dianggap Belum ditangani dan ditandai "Tidak dikonfirmasi". Jawaban tidak bisa diubah setelah siklus ditutup.',
      confirmLabel: 'Tutup siklus',
    });
    if (!ok) return;
    try { await apiJson('/admin/verification/close-now', { method: 'POST' }); showToast('Siklus ditutup'); loadVerification(); }
    catch (err) { showToast(err.message, 'error'); }
  });

  if (data.history.length) {
    const hist = el('section', 'panel gov-history-panel');
    hist.appendChild(el('h2', null, 'Siklus sebelumnya'));
    const ul = el('ul', 'gov-report-list');
    data.history.forEach((c) => {
      ul.appendChild(el('li', null,
        `${formatDay(c.period_start)} · ${c.dijawab} dijawab, ${c.kedaluwarsa} tidak dikonfirmasi${c.trigger === 'manual' ? ' · manual' : ''}${c.trigger === 'contoh' ? ' · contoh' : ''}`));
    });
    hist.appendChild(ul);
    root.appendChild(hist);
  }
  const back = el('p', 'gov-summary');
  const link = el('a', null, 'Lihat dampaknya di dashboard prioritas');
  link.href = '/dashboard';
  back.appendChild(link);
  root.appendChild(back);
}

async function loadVerification() {
  try {
    ver.data = await apiJson('/admin/verification');
    renderVerification();
  } catch (err) {
    root.textContent = '';
    errorBox(root, `Gagal memuat verifikasi: ${err.message}`);
  }
}

// Mulai

document.addEventListener('DOMContentLoaded', () => {
  initAuthChrome();
  if (!root) return;
  if (view === 'verifikasi') loadVerification();
  else {
    loadDashboard();
    document.addEventListener('visibilitychange', () => { if (!document.hidden && !root.querySelector('.gov-error')) loadDashboard(); });
  }
});
