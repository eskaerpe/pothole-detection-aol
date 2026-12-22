const CSRF_STORAGE_KEY = 'ruas_csrf_token';
const NO_REVIEW_TOKEN = '__no_review__';

const STATUS_LABELS = {
  pending: 'Baru masuk',
  selected: 'Antre batch',
  rejected: 'Ditolak',
  not_started: 'Belum diproses',
  queued: 'Menunggu giliran',
  processing: 'Diproses',
  succeeded: 'Selesai',
  failed: 'Gagal diproses',
  interrupted: 'Terinterupsi',
};

const REVIEW_LABELS = {
  not_reviewed: 'Belum ditinjau',
  confirmed: 'Ada dugaan terkonfirmasi',
  no_confirmed_finding: 'Tidak ada dugaan terkonfirmasi',
  needs_further_inspection: 'Perlu pemeriksaan lanjutan',
};

const JUDGMENT_LABELS = {
  confirmed: 'Tepat',
  false_positive: 'Salah deteksi',
};

const REVIEW_SHORT_LABELS = {
  not_reviewed: 'Belum ditinjau',
  confirmed: 'Terkonfirmasi',
  no_confirmed_finding: 'Tidak ada temuan',
  needs_further_inspection: 'Perlu inspeksi',
};

// Alur kerja admin: empat tahap berurutan + dua tampilan tambahan.
const STAGES = [
  ['pending', 'Pilih laporan', 'Video baru, belum diproses AI'],
  ['processing', 'Proses AI', 'Antre, berjalan, atau gagal'],
  ['to_review', 'Tinjau hasil', 'Menunggu keputusan Anda'],
  ['done', 'Selesai', 'Keputusan sudah disimpan'],
];
const EXTRA_FILTERS = [
  ['rejected', 'Ditolak'],
  ['all', 'Semua laporan'],
];
const STATUS_FILTERS = [...STAGES.map(([v, l]) => [v, l]), ...EXTRA_FILTERS];
const STAGE_INFO = {
  pending: ['Pilih laporan untuk diproses AI', 'Centang video yang layak, lalu tekan Proses dengan AI. Buka laporan untuk menonton videonya atau menolaknya.'],
  processing: ['Pemrosesan AI', 'Laporan yang antre, sedang diperiksa model, atau gagal. Halaman memperbarui sendiri.'],
  to_review: ['Tinjau hasil AI', 'Buka laporan, tandai tiap kotak deteksi Tepat atau Salah deteksi, lalu simpan keputusan.'],
  done: ['Sudah ditinjau', 'Laporan yang keputusannya sudah disimpan. Keputusan tetap bisa direvisi.'],
  rejected: ['Laporan ditolak', 'Laporan yang tidak masuk pemrosesan AI beserta alasannya.'],
  all: ['Semua laporan', 'Seluruh laporan dari semua tahap.'],
};

const TAB_PANELS = ['results', 'review', 'history'];
// Hasil AI dan keputusan tampil dalam satu tab "Tinjau" agar peninjau tidak bolak-balik tab.
const TAB_BUTTONS = ['results', 'history'];
const TAB_LABELS = { results: 'Tinjau', review: 'Tinjau', history: 'Riwayat' };
const DETAIL_REGIONS = ['empty', 'header', 'video', 'actions', 'tabs', 'results', 'review', 'history'];
const DETAIL_CONTENT_REGIONS = DETAIL_REGIONS.filter((name) => name !== 'empty');
const REJECT_PRESETS = ['Video buram atau gelap', 'Bukan jalan raya', 'Laporan duplikat', 'Lainnya'];
const WORKER_OK_STATES = new Set(['running', 'idle', 'ready', 'active', 'processing']);
const WORKER_BAD_STATES = new Set(['stopped', 'error', 'failed', 'crashed', 'dead']);
const SINGLE_PANE_QUERY = '(max-width: 899px)';
const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)';

const INBOX_PAGE_SIZE = 10;

function pageBounds(total, requested, size) {
  const last = Math.max(1, Math.ceil(total / size));
  const page = Math.max(1, Math.min(last, requested));
  const start = (page - 1) * size;
  return { page, last, start, end: Math.min(total, start + size) };
}

const state = {
  reports: [],
  counters: null,
  batches: { active_batch_id: null, batches: [] },
  worker: null,
  selectedReportId: null,
  filter: null,
  inboxPage: 1,
  lastBatchActiveId: null,
  activeTab: 'results',
  lastUpdated: null,
  bulkBusy: false,
  moveFocusToDetail: false,
  detailData: null,
  lastOriginSelector: null,
  activeAttemptId: null,
  activeFrameIndex: 0,
  draftsByReport: {},
  inFlightSave: null,
  saveSeq: 0,
  acknowledgedSaveByReport: new Map(),
  rejectDrafts: {},
  lastSignatures: {
    reports: null,
    counters: null,
    batches: null,
    worker: null,
    detail: null,
    detailReportId: null,
  },
  detailLoadSeq: 0,
  pollDetailSeq: 0,
  workspaceSeq: 0,
  evidenceLoadSeq: 0,
  evidenceCache: new Map(),
  pollTimer: null,
  pollErrors: 0,
};

function getCsrfToken() {
  try {
    return window.sessionStorage.getItem(CSRF_STORAGE_KEY) || '';
  } catch (_err) {
    return '';
  }
}

function setCsrfToken(token) {
  try {
    if (token) {
      window.sessionStorage.setItem(CSRF_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(CSRF_STORAGE_KEY);
    }
  } catch (_err) {
    // Ignore storage denial in restricted contexts.
  }
}

function formatWib(isoText) {
  if (!isoText) return '-';
  const parsed = new Date(isoText);
  if (Number.isNaN(parsed.getTime())) return isoText;
  const formatted = new Intl.DateTimeFormat('id-ID', {
    timeZone: 'Asia/Jakarta',
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(parsed);
  return `${formatted} WIB`;
}

function formatWibShort(isoText) {
  if (!isoText) return '-';
  const parsed = new Date(isoText);
  if (Number.isNaN(parsed.getTime())) return isoText;
  const formatted = new Intl.DateTimeFormat('id-ID', {
    timeZone: 'Asia/Jakarta',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(parsed);
  return `${formatted} WIB`;
}

function formatDateId(value) {
  if (!value) return '-';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const parsed = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat('id-ID', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' }).format(parsed);
}

function formatRelative(isoText) {
  if (!isoText) return '';
  const parsed = new Date(isoText);
  if (Number.isNaN(parsed.getTime())) return '';
  const diffMin = Math.round((Date.now() - parsed.getTime()) / 60000);
  if (diffMin < 0 || diffMin >= 24 * 60) return '';
  if (diffMin < 1) return 'baru saja';
  const rtf = new Intl.RelativeTimeFormat('id-ID', { numeric: 'auto' });
  return diffMin < 60 ? rtf.format(-diffMin, 'minute') : rtf.format(-Math.floor(diffMin / 60), 'hour');
}

function formatClock(ms) {
  const total = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function showToast(message, tone = 'ok') {
  const region = document.querySelector('#toast-region');
  if (!region || !message) return;
  const toast = el('div', 'toast', message);
  toast.dataset.tone = tone;
  region.appendChild(toast);
  window.setTimeout(() => toast.remove(), tone === 'error' ? 7000 : 4000);
}

function primaryStatus(r) {
  const proc = r.effective_processing_status || 'not_started';
  const rev = r.review_disposition || 'not_reviewed';
  if (r.selection === 'rejected') return { kind: 'rejected', label: STATUS_LABELS.rejected };
  if (proc === 'failed' || proc === 'interrupted' || proc === 'processing' || proc === 'queued') {
    return { kind: proc, label: STATUS_LABELS[proc] };
  }
  if (proc === 'succeeded') {
    if (rev === 'not_reviewed') return { kind: 'needs_review', label: 'Perlu ditinjau' };
    return { kind: rev, label: REVIEW_SHORT_LABELS[rev] || rev };
  }
  if (r.selection === 'selected') return { kind: 'selected', label: STATUS_LABELS.selected };
  return { kind: 'pending', label: STATUS_LABELS.pending };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function pillClass(kind) {
  if (kind === 'succeeded' || kind === 'confirmed') return 'pill pill-ok';
  if (kind === 'failed' || kind === 'interrupted' || kind === 'rejected') return 'pill pill-err';
  if (kind === 'selected' || kind === 'processing' || kind === 'queued') return 'pill pill-info';
  if (kind === 'needs_further_inspection' || kind === 'needs_review') return 'pill pill-warn';
  return 'pill';
}

async function apiJson(url, options = {}) {
  const opts = {
    credentials: 'same-origin',
    ...options,
    headers: { ...(options.headers || {}) },
  };
  if (opts.method && opts.method !== 'GET') {
    const csrf = getCsrfToken();
    if (csrf) opts.headers['X-CSRF-Token'] = csrf;
  }
  const resp = await fetch(url, opts);
  let data = null;
  if (resp.status !== 204) {
    const text = await resp.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_err) {
        data = { detail: text };
      }
    }
  }
  if (resp.status === 401) {
    setCsrfToken('');
    window.location.reload();
    throw new Error('Sesi admin habis. Silakan masuk ulang.');
  }
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    if (data && data.detail !== undefined && data.detail !== null) {
      if (Array.isArray(data.detail)) {
        const msgs = data.detail.map((item) => (item && item.msg ? String(item.msg) : JSON.stringify(item)));
        detail = msgs.join('; ') || detail;
      } else {
        detail = String(data.detail);
      }
    }
    if (resp.status === 403 && detail.toLowerCase().includes('csrf')) {
      detail = 'Token keamanan CSRF tidak cocok. Muat ulang halaman admin lalu coba lagi.';
    }
    const err = new Error(detail);
    err.status = resp.status;
    err.detail = detail;
    throw err;
  }
  return data;
}

function captureFocusState(container) {
  const active = document.activeElement;
  if (!container || !active || !container.contains(active)) return null;
  const key = active.dataset ? active.dataset.focusKey : null;
  if (!key) return null;
  const snap = { key };
  if (typeof active.selectionStart === 'number' && typeof active.selectionEnd === 'number') {
    snap.selectionStart = active.selectionStart;
    snap.selectionEnd = active.selectionEnd;
    snap.selectionDirection = active.selectionDirection || 'none';
  }
  return snap;
}

function restoreFocusState(container, snap) {
  if (!container || !snap || !snap.key) return false;
  const escaped = window.CSS && typeof window.CSS.escape === 'function'
    ? window.CSS.escape(snap.key)
    : snap.key.replace(/"/g, '\\"');
  const target = container.querySelector(`[data-focus-key="${escaped}"]`);
  if (!target || target.hidden || target.disabled) return false;
  target.focus({ preventScroll: true });
  if (typeof snap.selectionStart === 'number' && typeof target.setSelectionRange === 'function') {
    try {
      target.setSelectionRange(snap.selectionStart, snap.selectionEnd, snap.selectionDirection || 'none');
    } catch (_err) {
      // Checkboxes and buttons do not support text selection ranges.
    }
  }
  return true;
}

function initLoginForm() {
  const loginForm = document.querySelector('#admin-login-form');
  if (!loginForm) return;
  const passwordInput = document.querySelector('#admin-password');
  const errorBox = document.querySelector('#login-error');
  const submitBtn = document.querySelector('#login-submit-btn');

  loginForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const password = passwordInput.value;
    if (!password) {
      errorBox.textContent = 'Masukkan kata sandi admin.';
      errorBox.hidden = false;
      passwordInput.focus();
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = 'Memeriksa kredensial...';
    errorBox.hidden = true;
    try {
      const resp = await fetch('/auth/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-Requested-With': 'XMLHttpRequest',
        },
        body: JSON.stringify({ password }),
      });
      const body = await resp.json().catch(() => null);
      if (!resp.ok) {
        errorBox.textContent = resp.status === 429
          ? 'Terlalu banyak percobaan login. Tunggu beberapa menit sebelum mencoba lagi.'
          : (body && body.detail ? String(body.detail) : 'Login gagal.');
        errorBox.hidden = false;
        errorBox.focus();
        return;
      }
      setCsrfToken(body.csrf_token);
      window.location.reload();
    } catch (_err) {
      errorBox.textContent = 'Gagal terhubung ke server otentikasi.';
      errorBox.hidden = false;
      errorBox.focus();
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Masuk sebagai admin';
    }
  });
}


function renderWorkerBanner() {
  const banner = document.querySelector('#worker-banner');
  if (!banner || !state.worker) return;
  const w = state.worker;
  let tone = 'neutral';
  let text;
  if (!w.worker_configured || w.detector_mode === 'unconfigured') {
    tone = 'danger';
    text = 'AI belum dipasang';
  } else if (!w.worker) {
    tone = 'warn';
    text = 'AI belum aktif';
  } else {
    const workerState = String(w.worker.state || '').toLowerCase();
    if (WORKER_OK_STATES.has(workerState)) tone = 'ok';
    else if (WORKER_BAD_STATES.has(workerState)) tone = 'danger';
    text = tone === 'ok' ? (w.detector_mode === 'simulated_fixture' ? 'AI siap (mode simulasi)' : 'AI siap') : (tone === 'danger' ? 'AI bermasalah' : `AI: ${w.worker.state}`);
  }
  const modeText = w.detector_mode === 'simulated_fixture'
    ? 'Mode simulasi (data contoh, bukan model AI nyata)'
    : (w.detector_mode === 'unconfigured' ? 'Detector belum dikonfigurasi' : `Model berjalan di komputer ini (${w.detector_mode})`);
  banner.textContent = text;
  banner.dataset.tone = tone;
  banner.title = `${modeText} · status proses latar: ${w.worker ? w.worker.state : '-'}`;
}

function renderLastUpdated() {
  const node = document.querySelector('#last-updated');
  if (!node || !state.lastUpdated) return;
  const seconds = Math.round((Date.now() - state.lastUpdated) / 1000);
  if (seconds < 10) node.textContent = 'Diperbarui baru saja';
  else if (seconds < 60) node.textContent = `Diperbarui ${seconds} detik lalu`;
  else node.textContent = `Diperbarui ${Math.floor(seconds / 60)} menit lalu`;
}


function renderCounters() {
  const box = document.querySelector('#counters-content');
  if (!box) return;
  box.textContent = '';
  if (!state.counters) {
    box.appendChild(el('p', 'hint', 'Statistik belum tersedia.'));
    return;
  }
  const c = state.counters;
  const groups = [
    {
      title: 'Laporan',
      main: `${c.reports.total} laporan`,
      rows: [
        ['Baru masuk', c.reports.pending],
        ['Antre batch', c.reports.selected],
        ['Ditolak', c.reports.rejected],
      ],
    },
    {
      title: 'Diproses AI',
      main: `${c.processing.succeeded_reports} selesai`,
      rows: [
        ['Belum diproses', c.processing.not_started],
        ['Antre / diproses', c.processing.queued + c.processing.processing],
        ['Gagal / terinterupsi', c.processing.failed_reports + c.processing.interrupted_reports],
        ['Total percobaan', c.attempts.total],
      ],
    },
    {
      title: 'Tinjauan manusia',
      main: `${c.review.eligible_reports} siap ditinjau`,
      rows: [
        ['Belum ditinjau', c.review.not_reviewed],
        ['Terkonfirmasi', c.review.confirmed],
        ['Tidak ditemukan', c.review.no_confirmed_finding],
        ['Perlu inspeksi', c.review.needs_further_inspection],
        ['Total riwayat tinjauan', c.review.total_review_records],
      ],
    },
    {
      title: 'Deteksi AI',
      main: `${c.detections.current_attempt_box_total} kotak`,
      rows: [
        ['Ditandai tepat', c.detections.confirmed_box_total],
        ['Ditandai salah deteksi', c.detections.false_positive_box_total],
        ['Belum ditandai', c.detections.unmarked_box_total],
        ['Video selesai tanpa deteksi', c.detections.zero_detection_succeeded_reports],
      ],
    },
  ];
  for (const group of groups) {
    const section = el('section', 'stat-group');
    section.append(el('h3', '', group.title), el('p', 'stat-main', group.main));
    const ul = el('ul', 'stat-list');
    for (const [label, value] of group.rows) {
      const li = el('li');
      const labelNode = label === 'Baru masuk' && group.title === 'Laporan'
        ? el('button', 'link-button', label) : el('span', '', label);
      if (labelNode.tagName === 'BUTTON') {
        labelNode.type = 'button';
        labelNode.dataset.counterFilter = 'pending';
        labelNode.addEventListener('click', () => {
          document.querySelector('[data-status-filter="pending"]').click();
        });
      }
      li.append(labelNode, el('strong', '', value));
      ul.appendChild(li);
    }
    section.appendChild(ul);
    box.appendChild(section);
  }
}

function setFilter(value) {
  if (state.filter !== value) state.inboxPage = 1;
  state.filter = value;
  renderInbox();
  if (!state.detailData) renderDetail(false);
}

function initStatusStrip() {
  const strip = document.querySelector('#status-strip');
  if (!strip) return;
  strip.textContent = '';
  const steps = el('ol', 'stage-steps');
  STAGES.forEach(([value, label, sub], idx) => {
    const li = el('li', 'stage-item');
    const btn = el('button', 'stage-btn status-chip');
    btn.type = 'button';
    btn.setAttribute('data-status-filter', value);
    const num = el('span', 'stage-num', value === 'done' ? '✓' : String(idx + 1));
    num.setAttribute('aria-hidden', 'true');
    const text = el('span', 'stage-text');
    text.append(el('span', 'chip-label', label), el('span', 'stage-sub', sub));
    btn.append(num, text, el('span', 'chip-count', '0'));
    btn.addEventListener('click', () => setFilter(value));
    li.appendChild(btn);
    steps.appendChild(li);
  });
  const extra = el('div', 'stage-extra');
  for (const [value, label] of EXTRA_FILTERS) {
    const btn = el('button', 'extra-filter status-chip');
    btn.type = 'button';
    btn.setAttribute('data-status-filter', value);
    btn.append(el('span', 'chip-label', label), el('span', 'chip-count', '0'));
    btn.addEventListener('click', () => setFilter(value));
    extra.appendChild(btn);
  }
  strip.append(steps, extra);
}

function renderStatusStrip() {
  const strip = document.querySelector('#status-strip');
  if (!strip) return;
  strip.querySelectorAll('[data-status-filter]').forEach((btn) => {
    const value = btn.getAttribute('data-status-filter');
    const count = state.reports.filter((r) => reportMatchesFilter(r, value)).length;
    btn.querySelector('.chip-count').textContent = String(count);
    btn.setAttribute('aria-pressed', value === state.filter ? 'true' : 'false');
    btn.dataset.zero = count === 0 ? 'true' : 'false';
    btn.dataset.attention = value === 'to_review' && count > 0 ? 'true' : 'false';
    if (value === 'processing') {
      const raw = getBatchProgress();
      const progress = raw && raw.done < raw.total ? raw : null;
      const sub = btn.querySelector('.stage-sub');
      if (sub) sub.textContent = progress ? `AI berjalan: ${progress.done} dari ${progress.total} selesai` : 'Antre, berjalan, atau gagal';
      btn.dataset.running = progress ? 'true' : 'false';
    }
  });
  // HP: strip tahap bisa digeser; pastikan tahap aktif terlihat tanpa menggulir halaman.
  if (strip.scrollWidth > strip.clientWidth && strip.dataset.scrolledFor !== String(state.filter)) {
    const active = strip.querySelector('[aria-pressed="true"]');
    if (active) {
      const item = active.closest('.stage-item') || active;
      strip.scrollLeft = Math.max(0, strip.scrollLeft + item.getBoundingClientRect().left - strip.getBoundingClientRect().left - 16);
      strip.dataset.scrolledFor = String(state.filter);
    }
  }
}


function reportMatchesFilter(report, filterVal) {
  const proc = report.effective_processing_status || 'not_started';
  const rev = report.review_disposition || 'not_reviewed';
  const rejected = report.selection === 'rejected';
  switch (filterVal) {
    case 'pending':
      // Tahap 1: belum diproses AI (termasuk yang sudah dicentang untuk batch berikutnya).
      return !rejected && proc === 'not_started' && !report.current_attempt_id && !report.active_batch_id;
    case 'processing':
      // Tahap 2: antre/berjalan di batch, atau gagal dan perlu diulang.
      return !rejected && (proc === 'queued' || proc === 'processing' || proc === 'failed' || proc === 'interrupted'
        || (Boolean(report.active_batch_id) && proc === 'not_started'));
    case 'to_review':
      return !rejected && proc === 'succeeded' && rev === 'not_reviewed';
    case 'done':
      return !rejected && proc === 'succeeded' && rev !== 'not_reviewed';
    case 'rejected':
      return rejected;
    default:
      return true;
  }
}

function canToggleSelect(r) {
  return !r.active_batch_id && !r.current_attempt_id && r.selection !== 'rejected';
}

function getEligibleSelected() {
  return state.reports.filter(
    (r) => r.selection === 'selected' && r.effective_processing_status !== 'succeeded' && !r.current_attempt_id,
  );
}

function getBatchProgress() {
  const activeId = state.batches && state.batches.active_batch_id;
  const list = (state.batches && state.batches.batches) || [];
  const active = activeId ? list.find((b) => b.batch_id === activeId) : null;
  if (!active) return null;
  const c = active.counts;
  const total = active.items ? active.items.length : c.succeeded + c.failed + c.interrupted + c.queued + c.processing;
  return { done: c.succeeded + c.failed + c.interrupted, total };
}

function isSinglePane() {
  return Boolean(window.matchMedia && window.matchMedia(SINGLE_PANE_QUERY).matches);
}

function openReportFromUi(reportId, originSelector, event) {
  state.lastOriginSelector = originSelector;
  state.moveFocusToDetail = isSinglePane() || !event || event.detail === 0;
  loadDetail(reportId, true);
}

async function setReportSelection(reportId, select, btn) {
  showInboxFeedback('');
  btn.disabled = true;
  try {
    await apiJson(`/admin/reports/${reportId}/${select ? 'select' : 'deselect'}`, { method: 'POST' });
    await refreshWorkspace();
    showToast(select ? 'Laporan masuk antrean batch' : 'Laporan dikeluarkan dari antrean');
  } catch (err) {
    btn.disabled = false;
    showInboxFeedback(`Gagal mengubah pilihan: ${err.detail || err.message}`);
  }
}


function showInboxFeedback(message) {
  const box = document.querySelector('#inbox-feedback');
  if (!box) return;
  if (!message) {
    box.hidden = true;
    box.textContent = '';
    return;
  }
  box.textContent = message;
  box.hidden = false;
  // The inbox is hidden while the detail view is open on narrow screens.
  if (box.offsetParent === null) showToast(message, 'error');
}

function renderSelectAll(filtered) {
  const box = document.querySelector('#select-all');
  if (!box) return;
  const selectable = filtered.filter(canToggleSelect);
  const selectedCount = selectable.filter((r) => r.selection === 'selected').length;
  box.disabled = selectable.length === 0 || state.bulkBusy;
  box.checked = selectable.length > 0 && selectedCount === selectable.length;
  box.indeterminate = selectedCount > 0 && selectedCount < selectable.length;
}

function syncDetailWithReports() {
  const detail = document.querySelector('#detail');
  if (!detail || !state.detailData) return;
  const header = detail.querySelector('[data-region="header"]');
  const actions = detail.querySelector('[data-region="actions"]');
  if (!header || !actions || header.hidden) return;
  renderHeaderRegion(header, state.detailData);
  renderActionsRegion(actions, state.detailData);
  renderNextBar(detail, state.detailData);
}


function renderPagination(page, total) {
  const nav = document.querySelector('#inbox-pagination');
  if (!nav) return;
  nav.hidden = total <= INBOX_PAGE_SIZE;
  document.querySelector('#inbox-page-label').textContent = `Halaman ${page.page} dari ${page.last}`;
  const input = document.querySelector('#inbox-jump');
  if (input.getAttribute('aria-invalid') === 'true') {
    document.querySelector('#inbox-jump-error').textContent = `Masukkan nomor halaman 1 sampai ${page.last}.`;
  }
  document.querySelector('#inbox-prev').disabled = page.page <= 1;
  document.querySelector('#inbox-next').disabled = page.page >= page.last;
}

function initPagination() {
  const form = document.querySelector('#inbox-jump-form');
  if (!form) return;
  const input = document.querySelector('#inbox-jump');
  const error = document.querySelector('#inbox-jump-error');
  const clearError = () => { error.textContent = ''; input.removeAttribute('aria-invalid'); };
  const navigate = (page) => {
    state.inboxPage = page;
    clearError();
    renderInbox();
  };
  document.querySelector('#inbox-prev').addEventListener('click', () => navigate(state.inboxPage - 1));
  document.querySelector('#inbox-next').addEventListener('click', () => navigate(state.inboxPage + 1));
  input.addEventListener('input', clearError);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const raw = input.value.trim();
    const total = state.reports.filter((r) => reportMatchesFilter(r, state.filter)).length;
    const last = pageBounds(total, state.inboxPage, INBOX_PAGE_SIZE).last;
    const requested = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(requested) || requested < 1 || requested > last) {
      input.setAttribute('aria-invalid', 'true');
      error.textContent = `Masukkan nomor halaman 1 sampai ${last}.`;
      return;
    }
    navigate(requested);
  });
}

function renderInbox() {
  const inbox = document.querySelector('#inbox');
  const countEl = document.querySelector('#selection-count');
  const startBtn = document.querySelector('#start-batch-btn');
  const hintEl = document.querySelector('#batch-bar-hint');
  if (!inbox || !countEl || !startBtn) return;

  renderStatusStrip();
  refreshStageGuide();

  const eligibleSelected = getEligibleSelected();
  const selectedCount = eligibleSelected.length;
  const activeBatch = state.batches && state.batches.active_batch_id;
  const workerReady = Boolean(state.worker && state.worker.worker_configured);
  const progress = getBatchProgress();

  countEl.textContent = `${selectedCount} laporan dipilih`;
  countEl.hidden = selectedCount === 0;
  startBtn.disabled = !workerReady || Boolean(activeBatch) || selectedCount === 0;
  if (activeBatch) startBtn.textContent = 'AI sedang berjalan';
  else startBtn.textContent = selectedCount > 0 ? `Proses ${selectedCount} laporan` : 'Proses dengan AI';
  let hintText = '';
  if (!workerReady) {
    hintText = 'AI belum dipasang di server, jadi laporan belum bisa diproses.';
  } else if (activeBatch) {
    hintText = progress
      ? `AI memproses ${progress.done} dari ${progress.total} laporan. Proses baru bisa dimulai setelah ini selesai.`
      : 'Proses AI sebelumnya belum ditutup. Tutup ringkasannya dulu sebelum memulai yang baru.';
  }
  hintEl.textContent = hintText;
  hintEl.hidden = !hintText;

  const workspaceEl = document.querySelector('#admin-workspace');
  const stageKey = state.filter || 'all';
  if (workspaceEl) workspaceEl.dataset.stage = stageKey;
  const info = STAGE_INFO[stageKey] || STAGE_INFO.all;
  const listHeading = document.querySelector('#inbox-heading');
  const listDesc = document.querySelector('#stage-desc');
  if (listHeading) listHeading.textContent = info[0];
  if (listDesc) listDesc.textContent = info[1];

  const filtered = state.reports.filter((r) => reportMatchesFilter(r, state.filter));
  const page = pageBounds(filtered.length, state.inboxPage, INBOX_PAGE_SIZE);
  state.inboxPage = page.page;
  renderPagination(page, filtered.length);
  renderSelectAll(filtered);

  const focusSnap = captureFocusState(inbox);
  inbox.textContent = '';
  if (state.reports.length === 0) {
    const empty = el('div', 'state');
    empty.append(
      el('strong', '', 'Belum ada laporan masuk'),
      el('p', '', 'Laporan dari masyarakat akan muncul di sini.'),
    );
    inbox.appendChild(empty);
    return;
  }
  if (filtered.length === 0) {
    const empty = el('div', 'state');
    const showAll = el('button', 'secondary-btn', 'Lihat semua laporan');
    showAll.type = 'button';
    showAll.addEventListener('click', () => setFilter('all'));
    empty.append(
      el('strong', '', ({
        pending: 'Tidak ada laporan baru',
        processing: 'Tidak ada yang sedang diproses AI',
        to_review: 'Semua hasil AI sudah ditinjau',
        done: 'Belum ada keputusan tersimpan',
        rejected: 'Tidak ada laporan yang ditolak',
      })[state.filter] || 'Tidak ada laporan di tahap ini'),
      el('p', '', 'Lanjutkan ke tahap lain atau lihat semua laporan.'),
      showAll,
    );
    inbox.appendChild(empty);
    return;
  }

  const list = el('div', 'report-list');
  for (const r of filtered.slice(page.start, page.end)) {
    const row = el('article', 'report');
    row.classList.toggle('is-active', r.id === state.selectedReportId);
    const selectable = canToggleSelect(r);
    const checkWrap = el('label', 'select-report');
    checkWrap.dataset.locked = selectable ? 'false' : 'true';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = r.selection === 'selected';
    checkbox.disabled = !selectable;
    checkbox.setAttribute('aria-label', `Pilih laporan ${r.road_location}`);
    checkbox.dataset.selectId = r.id;
    checkbox.dataset.focusKey = `select:${r.id}`;
    checkbox.addEventListener('change', async () => {
      showInboxFeedback('');
      checkbox.disabled = true;
      try {
        const endpoint = checkbox.checked ? 'select' : 'deselect';
        await apiJson(`/admin/reports/${r.id}/${endpoint}`, { method: 'POST' });
        await refreshWorkspace();
      } catch (err) {
        checkbox.checked = !checkbox.checked;
        showInboxFeedback(`Gagal mengubah pilihan: ${err.detail || err.message}`);
      } finally {
        checkbox.disabled = !selectable;
      }
    });
    checkWrap.appendChild(checkbox);

    const main = el('div', 'report-main');
    const top = el('div', 'report-top');
    const heading = el('h3', 'report-title');
    const openBtn = el('button', 'report-open', r.road_location || 'Laporan jalan');
    openBtn.type = 'button';
    openBtn.dataset.detailReportId = r.id;
    openBtn.dataset.focusKey = `inbox-detail:${r.id}`;
    if (r.id === state.selectedReportId) openBtn.setAttribute('aria-current', 'true');
    openBtn.addEventListener('click', (event) => {
      openReportFromUi(r.id, `[data-focus-key="inbox-detail:${r.id}"]`, event);
    });
    heading.appendChild(openBtn);
    const primary = primaryStatus(r);
    top.append(heading, el('span', pillClass(primary.kind), primary.label));
    main.appendChild(top);

    const relative = formatRelative(r.received_at);
    const metaParts = [`Video ${formatDateId(r.observed_date)}`, `masuk ${relative || formatWibShort(r.received_at)}`];
    if (r.current_attempt_id && (r.effective_processing_status || '') === 'succeeded') {
      metaParts.push(`${r.current_detection_count} kotak dari AI`);
    }
    const meta = el('p', 'report-meta', metaParts.join(' · '));
    meta.title = `Diterima ${formatWibShort(r.received_at)}`;
    main.appendChild(meta);

    if (r.selection === 'rejected' && r.rejection_reason) {
      main.appendChild(el('p', 'report-sub', `Alasan penolakan: ${r.rejection_reason}`));
    }

    row.append(checkWrap, main);
    list.appendChild(row);
  }
  inbox.appendChild(list);
  restoreFocusState(inbox, focusSnap);
  syncDetailWithReports();
}

function refreshStageGuide() {
  if (state.detailData) return;
  const region = document.querySelector('#detail [data-region="empty"]');
  if (!region) {
    if (!state.selectedReportId) renderDetail(false);
    return;
  }
  if (region.hidden) return;
  if (region.contains(document.activeElement) && document.activeElement !== document.body) return;
  renderStageGuide(region);
}


function renderBatchProgress() {
  const container = document.querySelector('#progress-content');
  const closeBtn = document.querySelector('#close-batch-btn');
  if (!container || !closeBtn) return;
  const focusSnap = captureFocusState(container);
  container.textContent = '';

  const batches = (state.batches && state.batches.batches) || [];
  const wsEl = document.querySelector('#admin-workspace');
  if (wsEl) wsEl.dataset.batchActive = state.batches && state.batches.active_batch_id ? 'true' : 'false';
  if (batches.length === 0) {
    closeBtn.hidden = true;
    const empty = el('div', 'state');
    empty.append(
      el('strong', '', 'Belum ada proses AI'),
      el('p', '', 'Ringkasan muncul di sini setelah Anda menekan Proses dengan AI.'),
    );
    container.appendChild(empty);
    return;
  }

  const latest = batches[0];
  const counts = latest.counts;
  const openItems = counts.queued > 0 || counts.processing > 0;
  const hasUnclosed = latest.active && !openItems && counts.queued === 0 && counts.processing === 0;
  closeBtn.hidden = !hasUnclosed;
  closeBtn.onclick = async () => {
    closeBtn.disabled = true;
    try {
      await apiJson(`/admin/batches/${latest.batch_id}/close`, { method: 'POST' });
      await refreshWorkspace();
      showToast('Ringkasan proses ditutup');
    } catch (err) {
      showInboxFeedback(`Gagal menutup ringkasan proses: ${err.detail || err.message}`);
    } finally {
      closeBtn.disabled = false;
    }
  };

  const head = el('p', 'batch-summary');
  head.append(
    el('strong', '', `${latest.items ? latest.items.length : ''} laporan`.trim()),
    el('span', latest.active ? pillClass('processing') : 'pill', latest.active ? (openItems ? 'Sedang berjalan' : 'Aktif') : 'Selesai'),
  );
  container.appendChild(head);
  const batchTotal = latest.items ? latest.items.length : counts.succeeded + counts.failed + counts.interrupted + counts.queued + counts.processing;
  const batchDone = counts.succeeded + counts.failed + counts.interrupted;
  const bar = document.createElement('progress');
  bar.className = 'batch-progress-bar';
  bar.max = Math.max(1, batchTotal);
  bar.value = batchDone;
  bar.setAttribute('aria-label', `Progres AI: ${batchDone} dari ${batchTotal} laporan`);
  container.appendChild(bar);
  container.appendChild(el('p', 'batch-progress-caption', `${batchDone} dari ${batchTotal} laporan sudah diproses`));
  container.appendChild(el('p', 'hint', `Selesai ${counts.succeeded} · Antre ${counts.queued} · Diproses ${counts.processing} · Gagal ${counts.failed} · Terinterupsi ${counts.interrupted}`));
  const progressSection = container.closest('.progress');
  if (progressSection) progressSection.dataset.active = latest.active ? 'true' : 'false';

  const ul = el('ul', 'batch-items-list');
  for (const item of latest.items) {
    const li = el('li', 'batch-item-row');
    const left = el('div', 'batch-item-info');
    const report = state.reports.find((r) => r.id === item.report_id);
    left.appendChild(el('strong', '', report ? report.road_location : `Laporan ${item.report_id.slice(0, 10)}`));
    left.appendChild(el('span', 'hint', `${STATUS_LABELS[item.status] || item.status}${item.error ? ` (${item.error})` : ''}`));
    li.appendChild(left);

    const right = el('div', 'report-actions');
    if (latest.active && (item.status === 'failed' || item.status === 'interrupted') && item.latest_attempt_id) {
      const retryBtn = el('button', 'secondary-btn', 'Ulangi video');
      retryBtn.type = 'button';
      retryBtn.dataset.focusKey = `batch-retry:${item.report_id}`;
      retryBtn.addEventListener('click', async () => {
        retryBtn.disabled = true;
        try {
          await apiJson(`/admin/attempts/${item.latest_attempt_id}/retry`, { method: 'POST' });
          await refreshWorkspace();
        } catch (err) {
          showInboxFeedback(`Gagal mengantrekan ulang: ${err.detail || err.message}`);
          retryBtn.disabled = false;
        }
      });
      right.appendChild(retryBtn);
    }
    const openBtn = el('button', 'link-button', 'Buka detail');
    openBtn.type = 'button';
    openBtn.dataset.focusKey = `batch-detail:${item.report_id}`;
    openBtn.addEventListener('click', (event) => {
      openReportFromUi(item.report_id, `[data-focus-key="batch-detail:${item.report_id}"]`, event);
    });
    right.appendChild(openBtn);
    li.appendChild(right);
    ul.appendChild(li);
  }
  container.appendChild(ul);
  restoreFocusState(container, focusSnap);
}

function parsePpmP6(buffer) {
  const bytes = new Uint8Array(buffer);
  let idx = 0;
  function nextToken() {
    while (idx < bytes.length) {
      const ch = bytes[idx];
      if (ch === 35) {
        while (idx < bytes.length && bytes[idx] !== 10) idx += 1;
      } else if (ch === 32 || ch === 9 || ch === 10 || ch === 13) {
        idx += 1;
      } else {
        break;
      }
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
  idx += 1; // single whitespace delimiter after maxval
  const expectedRgb = width * height * 3;
  if (bytes.length - idx !== expectedRgb) {
    throw new Error('Ukuran payload RGB tidak cocok');
  }
  return { width, height, rgb: bytes.subarray(idx) };
}

function renderEvidenceOverlays(overlayEl, width, height, frameDetections, judgmentsMap) {
  overlayEl.textContent = '';
  if (!width || !height) return;
  frameDetections.forEach((det, idx) => {
    const [x1, y1, x2, y2] = det.box;
    const verdict = judgmentsMap[det.id];
    const boxDiv = document.createElement('div');
    boxDiv.className = verdict === 'false_positive'
      ? 'evidence-box evidence-box-fp'
      : (verdict === 'confirmed' ? 'evidence-box evidence-box-confirmed' : 'evidence-box');
    boxDiv.style.left = `${(x1 / width) * 100}%`;
    boxDiv.style.top = `${(y1 / height) * 100}%`;
    boxDiv.style.width = `${((x2 - x1) / width) * 100}%`;
    boxDiv.style.height = `${((y2 - y1) / height) * 100}%`;
    const tagText = `#${idx + 1} · ${Math.round(det.confidence * 100)}%${verdict ? ` (${JUDGMENT_LABELS[verdict]})` : ''}`;
    const tag = el('span', 'evidence-box-tag', tagText);
    boxDiv.appendChild(tag);
    overlayEl.appendChild(boxDiv);
    const stageH = overlayEl.clientHeight;
    const stageW = overlayEl.clientWidth;
    if (stageH && (y1 / height) * stageH < tag.offsetHeight + 2) tag.classList.add('evidence-box-tag-below');
    if (stageW && (x1 / width) * stageW + tag.offsetWidth > stageW) tag.classList.add('evidence-box-tag-end');
  });
}

function drawPpmToCanvas(canvas, parsed) {
  canvas.width = parsed.width;
  canvas.height = parsed.height;
  const ctx = canvas.getContext('2d');
  const imgData = ctx.createImageData(parsed.width, parsed.height);
  const out = imgData.data;
  const rgb = parsed.rgb;
  for (let src = 0, dst = 0; src < rgb.length; src += 3, dst += 4) {
    out[dst] = rgb[src];
    out[dst + 1] = rgb[src + 1];
    out[dst + 2] = rgb[src + 2];
    out[dst + 3] = 255;
  }
  ctx.putImageData(imgData, 0, 0);
}

function cachePpmFrame(url, parsed) {
  if (state.evidenceCache.has(url)) state.evidenceCache.delete(url);
  state.evidenceCache.set(url, parsed);
  while (state.evidenceCache.size > 24) {
    const oldestKey = state.evidenceCache.keys().next().value;
    state.evidenceCache.delete(oldestKey);
  }
}

async function renderEvidenceCanvas(canvas, overlayEl, statusEl, url, frameDetections, judgmentsMap) {
  const evSeq = ++state.evidenceLoadSeq;
  const cached = state.evidenceCache.get(url);
  if (cached) {
    drawPpmToCanvas(canvas, cached);
    renderEvidenceOverlays(overlayEl, cached.width, cached.height, frameDetections, judgmentsMap);
    statusEl.textContent = `${cached.width}×${cached.height} piksel · ${frameDetections.length} kotak deteksi pada frame ini`;
    return;
  }

  statusEl.textContent = 'Memuat frame bukti privat...';
  overlayEl.textContent = '';
  try {
    const resp = await fetch(url, { credentials: 'same-origin' });
    if (evSeq !== state.evidenceLoadSeq || !canvas.isConnected) return;
    if (resp.status === 401) {
      setCsrfToken('');
      window.location.reload();
      return;
    }
    if (!resp.ok) {
      throw new Error(`Berkas bukti tidak dapat dibaca (HTTP ${resp.status})`);
    }
    const buf = await resp.arrayBuffer();
    if (evSeq !== state.evidenceLoadSeq || !canvas.isConnected) return;
    const parsed = parsePpmP6(buf);
    cachePpmFrame(url, parsed);
    drawPpmToCanvas(canvas, parsed);
    renderEvidenceOverlays(overlayEl, parsed.width, parsed.height, frameDetections, judgmentsMap);
    statusEl.textContent = `${parsed.width}×${parsed.height} piksel · ${frameDetections.length} kotak deteksi pada frame ini`;
  } catch (err) {
    if (evSeq !== state.evidenceLoadSeq || !statusEl.isConnected) return;
    statusEl.textContent = `Gagal menampilkan frame bukti: ${err.message}`;
  }
}

function getServerReviewId(data) {
  if (data && typeof data.expected_review_id === 'string' && data.expected_review_id.trim()) {
    return data.expected_review_id;
  }
  return data.current_review ? data.current_review.review_id : NO_REVIEW_TOKEN;
}

function getServerAttemptId(data) {
  return data.current_result ? data.current_result.attempt_id : null;
}

function buildConflictState(data, draft) {
  const serverReviewId = getServerReviewId(data);
  const serverAttemptId = getServerAttemptId(data);
  let kind = 'review_changed';
  if (!data.review_eligible) {
    kind = 'review_blocked';
  } else if (serverAttemptId !== draft.attemptId) {
    kind = 'attempt_changed';
  }
  return {
    kind,
    serverReviewId,
    serverAttemptId,
    serverReview: data.current_review || null,
    reviewEligible: Boolean(data.review_eligible),
    blockReason: data.review_block_reason || null,
  };
}

function seedDraftFromServer(data, options = {}) {
  const existing = state.draftsByReport[data.report_id];
  const curRev = data.current_review;
  const draft = {
    reportId: data.report_id,
    attemptId: getServerAttemptId(data),
    baseReviewId: getServerReviewId(data),
    disposition: curRev ? curRev.disposition : 'confirmed',
    note: curRev && curRev.note ? curRev.note : '',
    judgments: curRev ? { ...(curRev.detection_judgments || {}) } : {},
    dirty: false,
    editGeneration: existing ? existing.editGeneration : 0,
    conflict: null,
    feedback: options.preserveFeedback && existing ? existing.feedback : null,
  };
  state.draftsByReport[data.report_id] = draft;
  return draft;
}

function ensureDraft(data, options = {}) {
  const existing = state.draftsByReport[data.report_id];
  if (!existing) {
    return seedDraftFromServer(data);
  }
  if (!existing.dirty) {
    return seedDraftFromServer(data, { preserveFeedback: Boolean(options.fromPoll) });
  }
  // Only an explicit successful reload may resolve an unknown server state.
  if (existing.conflict && existing.conflict.kind === 'server_state_unknown') return existing;
  // Never rebase an active dirty draft on poll; surface conflict instead unless own save is in flight.
  const serverReviewId = getServerReviewId(data);
  const serverAttemptId = getServerAttemptId(data);
  const mismatch = serverReviewId !== existing.baseReviewId
    || serverAttemptId !== existing.attemptId
    || !data.review_eligible;
  if (mismatch) {
    const savingThis = Boolean(state.inFlightSave && state.inFlightSave.reportId === data.report_id);
    if (!savingThis || serverAttemptId !== existing.attemptId || !data.review_eligible) {
      const requiresResolution = Boolean(existing.conflict && existing.conflict.requiresResolution);
      existing.conflict = { ...buildConflictState(data, existing), ...(requiresResolution ? { requiresResolution: true } : {}) };
    }
  } else if (existing.conflict && existing.conflict.kind !== 'server_state_unknown' && !existing.conflict.requiresResolution) {
    existing.conflict = null;
  }
  return existing;
}

function markDraftDirty(reportId) {
  const draft = state.draftsByReport[reportId];
  if (!draft) return;
  draft.dirty = true;
  draft.editGeneration += 1;
  draft.feedback = null;
  updateReviewTabBadge();
}

function getSelectedAttempt(data) {
  if (!data) return null;
  if (data.current_result && (!state.activeAttemptId || data.current_result.attempt_id === state.activeAttemptId)) {
    return data.current_result;
  }
  return data.attempts.find((a) => a.attempt_id === state.activeAttemptId)
    || (data.attempts.length ? data.attempts[data.attempts.length - 1] : null);
}


function ensureDetailRegions(detail) {
  if (detail.querySelector('[data-region="empty"]')) {
    const found = {};
    for (const name of DETAIL_REGIONS) found[name] = detail.querySelector(`[data-region="${name}"]`);
    return found;
  }
  detail.textContent = '';
  const regions = {};
  for (const name of DETAIL_REGIONS) {
    const div = document.createElement('div');
    div.dataset.region = name;
    if (TAB_PANELS.includes(name)) {
      div.id = `panel-${name}`;
      div.setAttribute('role', 'tabpanel');
      div.setAttribute('aria-labelledby', `tab-${name}`);
    }
    regions[name] = div;
    detail.appendChild(div);
  }
  return regions;
}

function applyTabState() {
  const detail = document.querySelector('#detail');
  if (!detail) return;
  const showingHistory = state.activeTab === 'history';
  for (const key of TAB_PANELS) {
    const panel = detail.querySelector(`[data-region="${key}"]`);
    if (panel) panel.hidden = key === 'history' ? !showingHistory : showingHistory;
  }
  detail.querySelectorAll('.tab-btn').forEach((btn) => {
    const on = btn.dataset.tab === (showingHistory ? 'history' : 'results');
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
    btn.tabIndex = on ? 0 : -1;
  });
}

function setActiveTab(key, focusTab = false) {
  state.activeTab = key;
  applyTabState();
  if (focusTab) {
    const btn = document.querySelector(`#detail .tab-btn[data-tab="${key}"]`);
    if (btn) btn.focus();
  }
}

function onTabKeydown(event) {
  const idx = TAB_BUTTONS.indexOf(event.currentTarget.dataset.tab);
  let next = null;
  if (event.key === 'ArrowRight') next = TAB_BUTTONS[(idx + 1) % TAB_BUTTONS.length];
  else if (event.key === 'ArrowLeft') next = TAB_BUTTONS[(idx + TAB_BUTTONS.length - 1) % TAB_BUTTONS.length];
  else if (event.key === 'Home') next = TAB_BUTTONS[0];
  else if (event.key === 'End') next = TAB_BUTTONS[TAB_BUTTONS.length - 1];
  if (!next) return;
  event.preventDefault();
  setActiveTab(next, true);
}

function updateReviewTabBadge() {
  const btn = document.querySelector('#detail .tab-btn[data-tab="results"]');
  if (!btn) return;
  const data = state.detailData;
  const draft = data ? state.draftsByReport[data.report_id] : null;
  let kind = '';
  if (draft) {
    if (draft.conflict) kind = 'conflict';
    else if (draft.feedback && draft.feedback.kind === 'error') kind = 'error';
    else if (draft.dirty) kind = 'dirty';
  }
  let flag = btn.querySelector('.tab-flag');
  if (!kind) {
    if (flag) flag.remove();
    return;
  }
  if (!flag) {
    flag = el('span', 'tab-flag');
    btn.appendChild(flag);
  }
  flag.dataset.kind = kind;
  flag.textContent = kind === 'dirty' ? 'Belum disimpan' : (kind === 'conflict' ? 'Ada konflik' : 'Gagal disimpan');
}

function renderTabsRegion(region, data, selectedAttempt) {
  let list = region.querySelector('[role="tablist"]');
  if (!list) {
    list = el('div', 'tab-list');
    list.setAttribute('role', 'tablist');
    list.setAttribute('aria-label', 'Bagian detail laporan');
    for (const key of TAB_BUTTONS) {
      const btn = el('button', 'tab-btn');
      btn.type = 'button';
      btn.id = `tab-${key}`;
      btn.dataset.tab = key;
      btn.dataset.focusKey = `tab:${key}`;
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-controls', key === 'results' ? 'panel-results panel-review' : `panel-${key}`);
      btn.addEventListener('click', () => setActiveTab(key));
      btn.addEventListener('keydown', onTabKeydown);
      list.appendChild(btn);
    }
    region.appendChild(list);
  }
  const labels = {
    results: selectedAttempt ? `${TAB_LABELS.results} (${selectedAttempt.detections.length} kotak)` : TAB_LABELS.results,
    history: `${TAB_LABELS.history} (${data.attempts.length + data.review_history.length})`,
  };
  list.querySelectorAll('.tab-btn').forEach((btn) => {
    const flag = btn.querySelector('.tab-flag');
    btn.textContent = labels[btn.dataset.tab];
    if (flag) btn.appendChild(flag);
  });
  updateReviewTabBadge();
}

function openRejectDialog(reportId, origin) {
  const dialog = document.createElement('dialog');
  dialog.className = 'app-dialog reject-dialog';
  dialog.setAttribute('aria-labelledby', 'reject-title');
  const form = document.createElement('form');
  const title = el('h2', '', 'Tolak laporan?');
  title.id = 'reject-title';
  const intro = el('p', 'hint', 'Laporan yang ditolak tidak masuk batch AI.');

  const draft = state.rejectDrafts[reportId] || { preset: '', note: '' };
  const presetLabel = el('label', '', 'Alasan');
  presetLabel.htmlFor = 'reject-preset';
  const preset = document.createElement('select');
  preset.id = 'reject-preset';
  preset.required = true;
  const placeholder = el('option', '', 'Pilih alasan');
  placeholder.value = '';
  preset.appendChild(placeholder);
  for (const label of REJECT_PRESETS) {
    const opt = el('option', '', label);
    opt.value = label;
    preset.appendChild(opt);
  }
  preset.value = draft.preset;

  const noteLabel = el('label', '', 'Catatan (wajib jika memilih Lainnya)');
  noteLabel.htmlFor = 'reject-note';
  const note = document.createElement('textarea');
  note.id = 'reject-note';
  note.maxLength = 400;
  note.value = draft.note;
  const saveDraft = () => { state.rejectDrafts[reportId] = { preset: preset.value, note: note.value }; };
  preset.addEventListener('change', saveDraft);
  note.addEventListener('input', saveDraft);

  const feedback = el('p', 'error');
  feedback.setAttribute('role', 'alert');
  const actions = el('div', 'dialog-actions');
  const cancel = el('button', 'secondary-btn', 'Batal');
  cancel.type = 'button';
  cancel.addEventListener('click', () => dialog.close());
  const confirm = el('button', 'danger-btn', 'Tolak laporan');
  confirm.type = 'submit';
  actions.append(cancel, confirm);
  form.append(title, intro, presetLabel, preset, noteLabel, note, feedback, actions);

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const extra = note.value.trim();
    if (!preset.value) { feedback.textContent = 'Pilih alasan penolakan.'; preset.focus(); return; }
    if (preset.value === 'Lainnya' && !extra) { feedback.textContent = 'Tulis catatan untuk alasan Lainnya.'; note.focus(); return; }
    const reason = preset.value === 'Lainnya' ? extra : (extra ? `${preset.value}: ${extra}` : preset.value);
    confirm.disabled = true;
    try {
      await apiJson(`/admin/reports/${reportId}/reject`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ reason }) });
      delete state.rejectDrafts[reportId];
      dialog.close();
      await refreshWorkspace();
      showToast('Laporan ditolak');
      const detailEl = document.querySelector('#detail');
      if (detailEl && !detailEl.contains(document.activeElement)) detailEl.focus({ preventScroll: true });
    } catch (err) {
      feedback.textContent = `Penolakan gagal: ${err.detail || err.message}`;
      confirm.disabled = false;
    }
  });
  dialog.addEventListener('close', () => { dialog.remove(); if (origin.isConnected) origin.focus(); });
  dialog.appendChild(form);
  document.body.appendChild(dialog);
  dialog.showModal();
  preset.focus();
}

function openConfirmDialog({ title, body, confirmLabel, origin, onConfirm }) {
  const dialog = document.createElement('dialog');
  dialog.className = 'app-dialog';
  dialog.setAttribute('aria-labelledby', 'confirm-title');
  const form = document.createElement('form');
  const heading = el('h2', '', title);
  heading.id = 'confirm-title';
  const feedback = el('p', 'error');
  feedback.setAttribute('role', 'alert');
  const actions = el('div', 'dialog-actions');
  const cancel = el('button', 'secondary-btn', 'Batal');
  cancel.type = 'button';
  cancel.addEventListener('click', () => dialog.close());
  const confirm = el('button', '', confirmLabel);
  confirm.type = 'submit';
  actions.append(cancel, confirm);
  form.append(heading, el('p', '', body), feedback, actions);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    confirm.disabled = true;
    try {
      await onConfirm();
      dialog.close();
    } catch (err) {
      feedback.textContent = err.detail || err.message;
      confirm.disabled = false;
    }
  });
  dialog.addEventListener('close', () => { dialog.remove(); if (origin && origin.isConnected && !origin.disabled) origin.focus(); });
  dialog.appendChild(form);
  document.body.appendChild(dialog);
  dialog.showModal();
  confirm.focus();
}


function renderHeaderRegion(headerRegion, data) {
  const report = state.reports.find((r) => r.id === data.report_id);
  const primary = report ? primaryStatus(report) : { kind: data.selection, label: STATUS_LABELS[data.selection] || data.selection };
  const headerSig = JSON.stringify([
    data.report_id,
    data.road_location,
    data.selection,
    data.observed_date,
    data.received_at,
    data.rejection_reason,
    primary.kind,
    primary.label,
    state.filter,
    getReviewQueueNeighbors(data.report_id),
  ]);
  if (headerRegion.dataset.renderSig === headerSig) return;
  const focusSnap = captureFocusState(headerRegion);
  headerRegion.textContent = '';

  const backBtn = el('button', 'link-button back-link', 'Kembali ke daftar laporan');
  backBtn.setAttribute('aria-label', 'Tutup laporan dan kembali ke daftar');
  backBtn.type = 'button';
  backBtn.dataset.back = 'true';
  backBtn.dataset.focusKey = 'back';
  backBtn.addEventListener('click', () => {
    const target = state.lastOriginSelector ? document.querySelector(state.lastOriginSelector) : null;
    document.querySelector('.admin-layout').classList.remove('detail-open');
    if (!isSinglePane()) closeDetailPanel();
    if (target) target.focus();
  });

  const nav = getReviewQueueNeighbors(data.report_id);
  const queueRow = el('div', 'detail-queue');
  const stageLabel = (STAGE_INFO[state.filter || 'all'] || STAGE_INFO.all)[0];
  queueRow.appendChild(el('span', 'hint', nav.idx >= 0 ? `${stageLabel} · ${nav.idx + 1} dari ${nav.total}` : stageLabel));
  if (nav.next) {
    const nextBtn = el('button', 'secondary-btn next-report-btn', 'Laporan berikutnya');
    nextBtn.type = 'button';
    nextBtn.dataset.focusKey = 'next-report';
    nextBtn.addEventListener('click', () => openReportFromUi(nav.next.id, '[data-focus-key="next-report"]', null));
    queueRow.appendChild(nextBtn);
  }

  const titleRow = el('div', 'detail-title');
  const heading = el('h2', '', data.road_location || 'Laporan jalan');
  heading.id = 'detail-heading';
  titleRow.append(heading, el('span', pillClass(primary.kind), primary.label));
  headerRegion.append(backBtn, queueRow, titleRow);

  const metaList = document.createElement('dl');
  metaList.className = 'meta-grid';
  const addMeta = (dtText, ddNode) => {
    const row = document.createElement('div');
    const dd = el('dd');
    if (typeof ddNode === 'string') dd.textContent = ddNode;
    else dd.appendChild(ddNode);
    row.append(el('dt', '', dtText), dd);
    metaList.appendChild(row);
  };
  addMeta('Tanggal video', formatDateId(data.observed_date));
  addMeta('Diterima', formatWibShort(data.received_at));
  const idWrap = el('span', 'id-copy');
  idWrap.appendChild(el('code', '', data.report_id.slice(0, 12)));
  const copyBtn = el('button', 'link-button copy-id', 'Salin ID');
  copyBtn.type = 'button';
  copyBtn.dataset.focusKey = 'copy-id';
  copyBtn.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(data.report_id);
      showToast('ID laporan disalin');
    } catch (_err) {
      showToast(`ID tidak dapat disalin otomatis. ID lengkap: ${data.report_id}`, 'error');
    }
  });
  idWrap.appendChild(copyBtn);
  addMeta('ID laporan', idWrap);
  if (data.rejection_reason) addMeta('Alasan penolakan', data.rejection_reason);
  headerRegion.appendChild(metaList);

  headerRegion.dataset.renderSig = headerSig;
  restoreFocusState(headerRegion, focusSnap);
}

function renderActionsRegion(region, data) {
  const report = state.reports.find((r) => r.id === data.report_id);
  const canSelect = Boolean(report && canToggleSelect(report));
  const canReject = Boolean(report && report.selection === 'pending' && !report.active_batch_id && !report.current_attempt_id);
  const mode = canSelect ? report.selection : 'none';
  const sig = JSON.stringify([data.report_id, mode, canReject]);
  if (region.dataset.renderSig === sig) return;
  const focusSnap = captureFocusState(region);
  region.textContent = '';
  region.classList.add('detail-actions');

  if (canSelect && report.selection === 'pending') {
    const add = el('button', '', 'Pilih untuk diproses AI');
    add.type = 'button';
    add.dataset.focusKey = 'detail-select';
    add.addEventListener('click', () => setReportSelection(report.id, true, add));
    region.appendChild(add);
  } else if (canSelect && report.selection === 'selected') {
    const remove = el('button', 'secondary-btn', 'Batalkan pilihan');
    remove.type = 'button';
    remove.dataset.focusKey = 'detail-deselect';
    remove.addEventListener('click', () => setReportSelection(report.id, false, remove));
    region.append(remove, el('p', 'hint', 'Laporan ini sudah dipilih. Tekan Proses di daftar untuk menjalankan AI.'));
  }
  if (canReject) {
    const reject = el('button', 'danger-btn detail-reject', 'Tolak laporan');
    reject.type = 'button';
    reject.dataset.focusKey = 'detail-reject';
    reject.addEventListener('click', () => openRejectDialog(report.id, reject));
    region.appendChild(reject);
  }
  region.dataset.empty = region.childElementCount === 0 ? 'true' : 'false';
  region.dataset.renderSig = sig;
  restoreFocusState(region, focusSnap);
}


function renderVideoRegion(videoRegion, data) {
  let video = videoRegion.querySelector('video.media-player');
  if (video && video.dataset.reportId === data.report_id) {
    return;
  }
  videoRegion.textContent = '';
  videoRegion.appendChild(el('h3', 'visually-hidden', 'Video laporan privat'));
  video = document.createElement('video');
  video.className = 'media-player';
  video.controls = true;
  video.preload = 'metadata';
  video.dataset.reportId = data.report_id;
  video.dataset.focusKey = 'video';
  video.setAttribute('aria-label', `Video laporan ${data.road_location || ''}`.trim());
  video.src = `/admin/reports/${data.report_id}/media`;
  videoRegion.appendChild(video);
}

function getCurrentFrameContext(data, selectedAttempt) {
  const frames = (selectedAttempt && selectedAttempt.evidence_frames) || [];
  if (!frames.length) return null;
  if (state.activeFrameIndex >= frames.length) state.activeFrameIndex = 0;
  const currentFrame = frames[state.activeFrameIndex];
  const isCurrent = Boolean(data.current_result && selectedAttempt.attempt_id === data.current_result.attempt_id);
  const evUrl = isCurrent
    ? `/admin/reports/${data.report_id}/evidence/${currentFrame.evidence_ref}`
    : `/admin/attempts/${selectedAttempt.attempt_id}/evidence/${currentFrame.evidence_ref}`;
  const frameDets = selectedAttempt.detections.filter((d) => d.frame_index === currentFrame.frame_index);
  return { frames, currentFrame, evUrl, frameDets };
}

function syncResultsJudgmentsInPlace(resultsRegion, data, selectedAttempt, judgmentsMap) {
  if (!selectedAttempt) return;
  const rows = resultsRegion.querySelectorAll('.detection-row');
  rows.forEach((row) => {
    const detId = row.dataset.detectionId;
    if (!detId) return;
    row.querySelectorAll('.judgment-btn').forEach((btn) => {
      const val = btn.dataset.judgmentValue;
      btn.setAttribute('aria-pressed', judgmentsMap[detId] === val ? 'true' : 'false');
    });
  });

  const frameCtx = getCurrentFrameContext(data, selectedAttempt);
  const overlay = resultsRegion.querySelector('.evidence-boxes');
  if (frameCtx && overlay) {
    const cached = state.evidenceCache.get(frameCtx.evUrl);
    if (cached) {
      renderEvidenceOverlays(overlay, cached.width, cached.height, frameCtx.frameDets, judgmentsMap);
    }
  }
}


function renderResultsRegion(resultsRegion, data, selectedAttempt, draft) {
  const isCurrent = Boolean(data.current_result && selectedAttempt && selectedAttempt.attempt_id === data.current_result.attempt_id);
  const renderSig = JSON.stringify({
    reportId: data.report_id,
    attempt: selectedAttempt,
    isCurrent,
    reviewEligible: data.review_eligible,
  });

  if (resultsRegion.dataset.renderSig === renderSig) {
    syncResultsJudgmentsInPlace(resultsRegion, data, selectedAttempt, draft.judgments);
    return;
  }

  const focusSnap = captureFocusState(resultsRegion);
  resultsRegion.textContent = '';

  if (!selectedAttempt) {
    const msg = el('div', 'empty-state');
    msg.append(
      el('strong', '', 'AI belum memproses laporan ini'),
      el('p', '', 'Pilih laporan ini lalu tekan Proses dengan AI untuk menjalankan deteksi.'),
    );
    resultsRegion.appendChild(msg);
    resultsRegion.dataset.renderSig = renderSig;
    restoreFocusState(resultsRegion, focusSnap);
    return;
  }

  if (isCurrent && selectedAttempt.evidence_integrity === 'corrupt_or_missing') {
    const errBanner = el('div', 'message message-error');
    errBanner.append(
      el('strong', '', 'Berkas bukti hilang atau rusak pada disk'),
      el('p', '', 'Status verifikasi bukti gagal. Jangan menganggap hasil ini bebas lubang.'),
    );
    resultsRegion.appendChild(errBanner);
  } else if (selectedAttempt.status === 'failed' || selectedAttempt.status === 'interrupted') {
    const failBanner = el('div', 'message message-error');
    failBanner.append(
      el('strong', '', `Pemrosesan AI ${STATUS_LABELS[selectedAttempt.status].toLowerCase()}`),
      el('p', '', selectedAttempt.error ? `Keterangan aman: ${selectedAttempt.error}` : 'Pemrosesan tidak selesai. Video gagal tidak dianggap bebas lubang.'),
    );
    resultsRegion.appendChild(failBanner);
  } else if (selectedAttempt.status === 'succeeded' && selectedAttempt.detections.length === 0) {
    const zeroBanner = el('div', 'message message-warn');
    zeroBanner.append(
      el('strong', '', 'Selesai · 0 deteksi pada konfigurasi ini'),
      el('p', '', 'Tidak adanya deteksi AI bukan bukti bahwa ruas jalan bebas lubang.'),
    );
    resultsRegion.appendChild(zeroBanner);
  } else if (selectedAttempt.status === 'succeeded') {
    const nDet = selectedAttempt.detections.length;
    resultsRegion.appendChild(el('p', 'results-summary', `${isCurrent ? '' : 'Hasil lama: '}AI menandai ${nDet} kemungkinan lubang. Periksa tiap kotak, lalu tandai Tepat atau Salah deteksi.`));
  }

  const frames = selectedAttempt.evidence_frames || [];
  let stage = null;
  let paintActiveFrame = null;
  const detCountByFrame = new Map();
  selectedAttempt.detections.forEach((d) => detCountByFrame.set(d.frame_index, (detCountByFrame.get(d.frame_index) || 0) + 1));
  if (frames.length > 0) {
    const autoKey = `${data.report_id}:${selectedAttempt.attempt_id}`;
    if (state.frameAutoPickKey !== autoKey) {
      state.frameAutoPickKey = autoKey;
      const firstWithDet = frames.findIndex((f) => detCountByFrame.has(f.frame_index));
      if (firstWithDet >= 0) state.activeFrameIndex = firstWithDet;
    }
    if (state.activeFrameIndex >= frames.length) state.activeFrameIndex = 0;
    stage = el('div', 'evidence-stage');
    const detFrameTotal = frames.filter((f) => detCountByFrame.has(f.frame_index)).length;
    const framesKey = `${data.report_id}:${selectedAttempt.attempt_id}`;
    const canFilterFrames = detFrameTotal > 0 && detFrameTotal < frames.length;
    if (!state.showAllFramesKeys) state.showAllFramesKeys = new Set();
    const showAll = () => !canFilterFrames || state.showAllFramesKeys.has(framesKey);
    const stageHead = el('div', 'evidence-head');
    stageHead.appendChild(el('h3', '', 'Frame bukti'));
    const legend = el('p', 'hint evidence-legend', '');
    let toggleFrames = null;
    if (canFilterFrames) {
      toggleFrames = el('button', 'link-button frames-toggle', '');
      toggleFrames.type = 'button';
      toggleFrames.dataset.focusKey = 'frames-toggle';
    }
    stageHead.appendChild(legend);
    if (toggleFrames) stageHead.appendChild(toggleFrames);
    stage.appendChild(stageHead);
    const tabs = el('div', 'evidence-tabs');
    const applyFrameFilter = () => {
      const all = showAll();
      tabs.querySelectorAll('button').forEach((b, i) => {
        b.hidden = !all && !b.dataset.detections && i !== state.activeFrameIndex;
      });
      legend.textContent = all
        ? `${frames.length} frame sampel, ${detFrameTotal} berisi kotak (bertitik oranye).`
        : `${detFrameTotal} dari ${frames.length} frame sampel berisi kotak.`;
      if (toggleFrames) toggleFrames.textContent = all ? 'Hanya frame berkotak' : `Tampilkan semua ${frames.length} frame`;
    };
    if (toggleFrames) {
      toggleFrames.addEventListener('click', () => {
        if (state.showAllFramesKeys.has(framesKey)) state.showAllFramesKeys.delete(framesKey);
        else state.showAllFramesKeys.add(framesKey);
        applyFrameFilter();
      });
    }
    const canvasWrap = el('div', 'evidence-canvas-wrap');
    const canvas = document.createElement('canvas');
    const overlay = el('div', 'evidence-boxes');
    canvasWrap.append(canvas, overlay);
    const canvasInfo = el('p', 'hint', '');

    paintActiveFrame = () => {
      const ctx = getCurrentFrameContext(data, selectedAttempt);
      if (!ctx) return;
      applyFrameFilter();
      canvas.setAttribute('aria-label', `Frame bukti ${ctx.currentFrame.frame_index}`);
      tabs.querySelectorAll('button').forEach((tabBtn, tIdx) => {
        const active = tIdx === state.activeFrameIndex;
        tabBtn.className = `${active ? '' : 'secondary-btn'}${tabBtn.dataset.detections ? ' has-detections' : ''}`;
        tabBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      const activeTab = tabs.children[state.activeFrameIndex];
      if (activeTab && tabs.scrollWidth > tabs.clientWidth) {
        tabs.scrollLeft = Math.max(0, activeTab.offsetLeft - (tabs.clientWidth - activeTab.offsetWidth) / 2);
      }
      const activeDraft = state.draftsByReport[data.report_id] || draft;
      renderEvidenceCanvas(canvas, overlay, canvasInfo, ctx.evUrl, ctx.frameDets, activeDraft.judgments);
    };

    frames.forEach((f, idx) => {
      const nDet = detCountByFrame.get(f.frame_index) || 0;
      const btn = el('button', `${idx === state.activeFrameIndex ? '' : 'secondary-btn'}${nDet ? ' has-detections' : ''}`, formatClock(f.timestamp_ms));
      btn.type = 'button';
      if (nDet) {
        btn.dataset.detections = String(nDet);
        btn.appendChild(el('span', 'frame-det-count', ` · ${nDet} kotak`));
      }
      btn.title = `Frame ${f.frame_index} (${(f.timestamp_ms / 1000).toFixed(2)} detik)${nDet ? ` · ${nDet} kotak deteksi` : ' · tanpa deteksi'}`;
      btn.setAttribute('aria-label', btn.title);
      btn.dataset.focusKey = `frame:${f.frame_index}`;
      btn.setAttribute('aria-pressed', idx === state.activeFrameIndex ? 'true' : 'false');
      btn.addEventListener('click', () => {
        state.activeFrameIndex = idx;
        paintActiveFrame();
      });
      tabs.appendChild(btn);
    });

    stage.append(canvasWrap, tabs, canvasInfo);
    resultsRegion.appendChild(stage);
    applyFrameFilter();
    paintActiveFrame();
    requestAnimationFrame(() => { if (paintActiveFrame && stage.isConnected) { const t = tabs.children[state.activeFrameIndex]; if (t && tabs.scrollWidth > tabs.clientWidth) tabs.scrollLeft = Math.max(0, t.offsetLeft - (tabs.clientWidth - t.offsetWidth) / 2); } });
  }

  if (selectedAttempt.detections.length > 0) {
    const detBlock = el('div', 'detection-block');
    detBlock.appendChild(el('h3', '', 'Kotak dari AI'));
    detBlock.appendChild(el('p', 'hint', 'Skor model menunjukkan seberapa yakin AI pada kotak itu, bukan kepastian ada lubang.'));
    const detList = el('ul', 'detection-list');
    selectedAttempt.detections.forEach((det, idx) => {
      const li = el('li', 'detection-row');
      li.dataset.detectionId = det.id;
      const info = el('div', 'detection-info');
      const confPct = Math.round(det.confidence * 100);
      const title = el('strong', '', `Kotak #${idx + 1} · detik ${formatClock(det.timestamp_ms)}`);
      const sub = el('span', 'hint', `Skor model ${confPct}% · frame ${det.frame_index}`);
      sub.title = `Label ${det.label} · koordinat kotak [${det.box.map((n) => Math.round(n)).join(', ')}]`;
      const navLinks = el('span', 'detection-links');
      info.append(title, sub, navLinks);
      li.appendChild(info);

      const ctrls = el('div', 'judgment-controls');
      const frameIdx = frames.findIndex((f) => f.frame_index === det.frame_index);
      if (frameIdx >= 0 && paintActiveFrame) {
        const show = el('button', 'link-button show-frame-btn', 'Lihat frame');
        show.type = 'button';
        show.dataset.focusKey = `show-frame:${det.id}`;
        show.addEventListener('click', () => {
          state.activeFrameIndex = frameIdx;
          paintActiveFrame();
          const target = resultsRegion.querySelector('.evidence-canvas-wrap');
          const reduce = window.matchMedia && window.matchMedia(REDUCED_MOTION_QUERY).matches;
          if (target) target.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
        });
        navLinks.appendChild(show);
      }
      const jump = el('button', 'link-button jump-btn', 'Putar di video');
      jump.type = 'button';
      jump.dataset.focusKey = `jump:${det.id}`;
      jump.addEventListener('click', () => {
        const video = document.querySelector('#detail video.media-player');
        if (!video) return;
        const target = det.timestamp_ms / 1000;
        if (video.readyState >= 1) {
          video.currentTime = target;
        } else {
          video.addEventListener('loadedmetadata', () => { video.currentTime = target; }, { once: true });
          video.load();
        }
        const reduce = window.matchMedia && window.matchMedia(REDUCED_MOTION_QUERY).matches;
        video.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
        const played = video.play();
        if (played && typeof played.catch === 'function') played.catch(() => {});
      });
      navLinks.appendChild(jump);

      if (isCurrent && data.review_eligible) {
        for (const [val, label] of [['confirmed', 'Tepat'], ['false_positive', 'Salah deteksi']]) {
          const btn = el('button', 'secondary-btn judgment-btn', label);
          btn.type = 'button';
          btn.dataset.judgmentValue = val;
          btn.dataset.focusKey = `judgment:${det.id}:${val}`;
          const active = draft.judgments[det.id] === val;
          btn.setAttribute('aria-pressed', active ? 'true' : 'false');
          btn.addEventListener('click', () => {
            const curDraft = state.draftsByReport[data.report_id];
            if (!curDraft) return;
            if (curDraft.judgments[det.id] === val) {
              delete curDraft.judgments[det.id];
            } else {
              curDraft.judgments[det.id] = val;
            }
            markDraftDirty(data.report_id);
            syncResultsJudgmentsInPlace(resultsRegion, state.detailData || data, selectedAttempt, curDraft.judgments);
            const reviewRegion = document.querySelector('#detail [data-region="review"]');
            if (reviewRegion && state.detailData && state.detailData.report_id === data.report_id) {
              syncReviewFeedbackAndConflict(reviewRegion, state.detailData, curDraft);
            }
          });
          ctrls.appendChild(btn);
        }
      }
      if (ctrls.childElementCount) li.appendChild(ctrls);
      detList.appendChild(li);
    });
    detBlock.appendChild(detList);
    // Bukti dan keputusan per kotak berdampingan: frame di kiri, daftar kotak di kanan.
    const grid = el('div', 'review-grid');
    if (stage) {
      resultsRegion.insertBefore(grid, stage);
      grid.append(stage, detBlock);
    } else {
      resultsRegion.appendChild(grid);
      grid.appendChild(detBlock);
    }
  }

  const attDl = document.createElement('dl');
  attDl.className = 'meta-grid';
  const prov = selectedAttempt.provenance;
  const cov = selectedAttempt.coverage;
  const attMeta = [
    ['Percobaan ditampilkan', `${selectedAttempt.attempt_id.slice(0, 12)} (${isCurrent ? 'hasil aktif' : 'riwayat'}) · ${STATUS_LABELS[selectedAttempt.status] || selectedAttempt.status}`],
    ['Model & pengambilan sampel', prov ? `${prov.model_id} · ${prov.config_id} · ${prov.sampling_policy}` : '-'],
    ['Cakupan sampel', cov ? `${cov.samples} sampel dari ${cov.source_frames_is_lower_bound === true ? 'setidaknya ' : ''}${cov.source_frames} frame sumber${cov.source_frames_is_lower_bound == null ? ' (kepastian jumlah tidak diketahui)' : ''} · bin terlewat: ${cov.missed_bins} · lengkap: ${cov.coverage_complete ? 'ya' : 'tidak'}` : 'Tidak tersedia'],
    ['Kotak deteksi (bukan lubang unik)', String(selectedAttempt.detections.length)],
  ];
  for (const [k, v] of attMeta) {
    const d = document.createElement('div');
    d.append(el('dt', '', k), el('dd', '', v));
    attDl.appendChild(d);
  }
  const tech = el('details', 'tech-details');
  tech.append(el('summary', '', 'Detail teknis'), attDl);
  resultsRegion.appendChild(tech);

  resultsRegion.dataset.renderSig = renderSig;
  restoreFocusState(resultsRegion, focusSnap);
}

function formatReviewError(err) {
  const raw = String((err && (err.detail || err.message)) || 'Gagal menyimpan tinjauan.');
  if (err && err.status === 422 && raw.includes('no_confirmed_finding')) {
    return {
      title: 'Tinjauan ditolak validasi',
      text: 'Keputusan "Tidak ada dugaan terkonfirmasi" tidak dapat disimpan selama masih ada kotak bertanda "Tepat". Ubah keputusan tinjauan atau perbarui penandaan kotak terlebih dahulu.',
    };
  }
  return {
    title: 'Gagal menyimpan tinjauan',
    text: raw,
  };
}

function renderConflictBox(conflictEl, data, draft) {
  const conflict = draft && draft.conflict;
  if (!conflict) {
    conflictEl.hidden = true;
    conflictEl.textContent = '';
    conflictEl.dataset.conflictSig = '';
    return;
  }
  const canRebase = Boolean(conflict.reviewEligible && conflict.serverAttemptId === draft.attemptId);
  const sig = JSON.stringify({ conflict, canRebase, reportId: data.report_id });
  if (conflictEl.dataset.conflictSig === sig && !conflictEl.hidden) {
    return;
  }

  const focusSnap = captureFocusState(conflictEl);
  conflictEl.textContent = '';
  conflictEl.appendChild(el('strong', '', 'Konflik revisi tinjauan'));

  let bodyText = 'Revisi tinjauan baru telah tersimpan di server saat draf Anda sedang terbuka. Draf lokal Anda tetap dipertahankan.';
  if (conflict.kind === 'server_state_unknown') {
    bodyText = 'Status terbaru server tidak dapat dimuat. Draf lokal tetap dipertahankan; muat ulang sebelum melanjutkan.';
  } else if (conflict.kind === 'review_blocked') {
    bodyText = conflict.blockReason === 'retry or processing in progress'
      ? 'Pemrosesan atau percobaan ulang sedang berjalan di server sehingga tinjauan sementara dikunci. Draf lokal Anda tetap dipertahankan.'
      : 'Status laporan di server tidak lagi memiliki percobaan sukses aktif. Draf lokal Anda tetap dipertahankan.';
  } else if (conflict.kind === 'attempt_changed') {
    bodyText = `Percobaan aktif pada server berubah menjadi ${conflict.serverAttemptId ? conflict.serverAttemptId.slice(0, 12) : '-'}. Draf lama tetap dipertahankan, namun penandaan kotak lama tidak dapat diterapkan ke percobaan baru.`;
  } else if (conflict.serverReview) {
    const sr = conflict.serverReview;
    bodyText = `Revisi baru (${REVIEW_LABELS[sr.disposition] || sr.disposition}) disimpan oleh ${sr.reviewer} pada ${formatWib(sr.reviewed_at)}. Draf lokal Anda tetap dipertahankan dan belum ditimpa.`;
  } else if (conflict.fallbackMessage) {
    bodyText = `Server menolak penyimpanan karena revisi berubah (${conflict.fallbackMessage}). Draf lokal Anda tetap dipertahankan.`;
  }
  conflictEl.appendChild(el('p', '', bodyText));

  if (conflict.serverReview && conflict.serverReview.note) {
    conflictEl.appendChild(el('p', 'hint', `Catatan server terbaru: ${conflict.serverReview.note}`));
  }

  const actions = el('div', 'conflict-actions');
  const reloadBtn = el('button', 'secondary-btn', 'Muat ulang revisi terbaru');
  reloadBtn.type = 'button';
  reloadBtn.dataset.conflictAction = 'reload';
  reloadBtn.dataset.focusKey = 'conflict-reload';
  reloadBtn.addEventListener('click', async () => {
    const curDraft = state.draftsByReport[data.report_id];
    const generation = curDraft ? curDraft.editGeneration : null;
    await loadDetail(data.report_id, false, false, { discardDraft: curDraft, generation });
    if (state.selectedReportId === data.report_id) {
      const disp = document.querySelector('#review-form input[name="disposition"]:checked');
      if (disp && !disp.disabled) {
        disp.focus({ preventScroll: true });
      } else {
        const detail = document.querySelector('#detail');
        if (detail) detail.focus({ preventScroll: true });
      }
    }
  });
  actions.appendChild(reloadBtn);

  if (canRebase) {
    const rebaseBtn = el('button', '', 'Pertahankan draf pada revisi terbaru');
    rebaseBtn.type = 'button';
    rebaseBtn.dataset.conflictAction = 'rebase';
    rebaseBtn.dataset.focusKey = 'conflict-resolve';
    rebaseBtn.addEventListener('click', () => {
      const curDraft = state.draftsByReport[data.report_id];
      if (!curDraft || !curDraft.conflict) return;
      curDraft.baseReviewId = curDraft.conflict.serverReviewId;
      curDraft.conflict = null;
      curDraft.editGeneration += 1;
      curDraft.feedback = {
        kind: 'ok',
        title: 'Basis revisi diperbarui',
        text: 'Draf lokal Anda dipertahankan pada revisi server terbaru. Tekan tombol simpan untuk mengirim revisi ini.',
      };
      const reviewRegion = document.querySelector('#detail [data-region="review"]');
      if (reviewRegion && state.detailData && state.detailData.report_id === data.report_id) {
        syncReviewFeedbackAndConflict(reviewRegion, state.detailData, curDraft);
      }
      const saveBtn = document.querySelector('#save-review-btn');
      if (saveBtn && !saveBtn.disabled) saveBtn.focus({ preventScroll: true });
    });
    actions.appendChild(rebaseBtn);
  }

  conflictEl.appendChild(actions);
  conflictEl.hidden = false;
  conflictEl.dataset.conflictSig = sig;
  restoreFocusState(conflictEl, focusSnap);
}

function renderFeedbackBox(revMsg, draft) {
  const fb = draft && draft.feedback;
  if (!fb) {
    revMsg.hidden = true;
    revMsg.textContent = '';
    revMsg.className = 'message';
    revMsg.setAttribute('role', 'status');
    revMsg.setAttribute('aria-live', 'polite');
    return;
  }
  if (fb.kind === 'error') {
    revMsg.className = 'message message-error';
    revMsg.setAttribute('role', 'alert');
    revMsg.removeAttribute('aria-live');
  } else {
    revMsg.className = 'message';
    revMsg.setAttribute('role', 'status');
    revMsg.setAttribute('aria-live', 'polite');
  }
  revMsg.textContent = '';
  revMsg.append(el('strong', '', fb.title), el('p', '', fb.text));
  revMsg.hidden = false;
}

function syncReviewFeedbackAndConflict(reviewRegion, data, draft) {
  const conflictEl = reviewRegion.querySelector('#review-conflict');
  if (conflictEl) renderConflictBox(conflictEl, data, draft);

  const revMsg = reviewRegion.querySelector('#review-feedback');
  if (revMsg) renderFeedbackBox(revMsg, draft);

  const saveBtn = reviewRegion.querySelector('#save-review-btn');
  if (saveBtn) {
    const savingThis = Boolean(state.inFlightSave && state.inFlightSave.reportId === data.report_id);
    saveBtn.disabled = savingThis || Boolean(draft.conflict);
    if (savingThis) {
      saveBtn.textContent = 'Menyimpan tinjauan...';
    } else {
      saveBtn.textContent = draft.baseReviewId !== NO_REVIEW_TOKEN
        ? 'Perbarui tinjauan (catat riwayat baru)'
        : 'Simpan tinjauan';
    }
  }
  updateReviewTabBadge();
}

async function submitReviewForReport(reportId, saveBtn) {
  const data = state.detailData && state.detailData.report_id === reportId ? state.detailData : null;
  const draft = state.draftsByReport[reportId];
  if (!data || !draft || !data.review_eligible || !data.current_result) return;
  if (state.inFlightSave || draft.conflict) return;

  const dispEl = document.querySelector('#review-form input[name="disposition"]:checked');
  const noteEl = document.querySelector('#review-note');
  if (state.selectedReportId === reportId && dispEl && noteEl) {
    draft.disposition = dispEl.value;
    draft.note = noteEl.value;
  }

  const hadSaveFocus = Boolean(saveBtn && document.activeElement === saveBtn);
  const scope = {
    requestId: ++state.saveSeq,
    reportId: data.report_id,
    attemptId: data.current_result.attempt_id,
    baseReviewId: draft.baseReviewId,
    editGeneration: draft.editGeneration,
    disposition: draft.disposition,
    note: draft.note,
    judgments: { ...draft.judgments },
    hadSaveFocus,
  };
  state.inFlightSave = scope;
  draft.feedback = null;

  const reviewRegion = document.querySelector('#detail [data-region="review"]');
  if (reviewRegion && state.selectedReportId === reportId && state.detailData && state.detailData.report_id === reportId) {
    syncReviewFeedbackAndConflict(reviewRegion, state.detailData, draft);
  }

  try {
    const savedReview = await apiJson(`/admin/reports/${scope.reportId}/reviews`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        attempt_id: scope.attemptId,
        disposition: scope.disposition,
        note: scope.note,
        detection_judgments: scope.judgments,
        expected_review_id: scope.baseReviewId,
      }),
    });

    state.acknowledgedSaveByReport.set(scope.reportId, scope.requestId);
    if (state.inFlightSave && state.inFlightSave.requestId === scope.requestId) {
      state.inFlightSave = null;
    }

    const curDraft = state.draftsByReport[scope.reportId];
    if (curDraft && curDraft.attemptId === scope.attemptId) {
      if (curDraft.editGeneration === scope.editGeneration &&
          !(curDraft.conflict && ['attempt_changed', 'review_blocked'].includes(curDraft.conflict.kind))) {
        curDraft.dirty = false;
        curDraft.baseReviewId = savedReview.review_id;
        curDraft.disposition = savedReview.disposition;
        curDraft.note = savedReview.note || '';
        curDraft.judgments = { ...(savedReview.detection_judgments || {}) };
        curDraft.conflict = null;
      } else if (curDraft.attemptId === scope.attemptId) {
        // Newer G2 edits happened while G1 was in flight: advance baseReviewId and keep G2 dirty.
        curDraft.baseReviewId = savedReview.review_id;
        if (curDraft.conflict && curDraft.conflict.kind === 'review_changed' && curDraft.conflict.serverReviewId === savedReview.review_id) {
          curDraft.conflict = null;
        }
      }
      curDraft.feedback = {
        kind: 'ok',
        title: 'Tinjauan tersimpan',
        text: `Revisi disimpan pada ${formatWib(savedReview.reviewed_at)} dan ditambahkan ke riwayat tinjauan.`,
      };
    }

  } catch (err) {
    if (state.inFlightSave && state.inFlightSave.requestId === scope.requestId) {
      state.inFlightSave = null;
    }
    const curDraft = state.draftsByReport[scope.reportId];
    if (!curDraft || curDraft.attemptId !== scope.attemptId) return;
    if (err.status === 409) {
      if (curDraft) {
        curDraft.dirty = true;
        // Lock immediately: a concurrent poll cannot resolve a rejected save.
        curDraft.conflict = {
          kind: 'server_state_unknown',
          serverReviewId: null,
          serverAttemptId: null,
          serverReview: null,
          reviewEligible: false,
          blockReason: null,
        };
        if (state.selectedReportId === scope.reportId) renderDetail(false);
        const recoveryNavSeq = state.detailLoadSeq;
        const recoveryDetail = state.detailData;
        try {
          const latest = await apiJson(`/admin/reports/${scope.reportId}/results`);
          if (recoveryNavSeq !== state.detailLoadSeq || state.draftsByReport[scope.reportId] !== curDraft || curDraft.attemptId !== scope.attemptId || curDraft.conflict?.kind !== 'server_state_unknown') return;
          const currentDetail = state.detailData;
          const pollUpdated = recoveryDetail !== currentDetail;
          if (pollUpdated && (!currentDetail || currentDetail.report_id !== scope.reportId)) return;
          let resolved = latest;
          if (pollUpdated) {
            const currentHistory = currentDetail.review_history;
            const latestHistory = latest.review_history;
            const comparable = getServerAttemptId(currentDetail) === getServerAttemptId(latest)
              && currentDetail.review_eligible === latest.review_eligible
              && currentDetail.review_block_reason === latest.review_block_reason
              && Array.isArray(currentHistory) && Array.isArray(latestHistory)
              && currentHistory.slice(0, Math.min(currentHistory.length, latestHistory.length))
                .every((review, i) => review.review_id === latestHistory[i].review_id);
            if (!comparable || (currentHistory.length === latestHistory.length && JSON.stringify(currentDetail) !== JSON.stringify(latest))) {
              // Without a total server version, incomparable snapshots must remain locked.
              return;
            }
            if (currentHistory.length > latestHistory.length) resolved = currentDetail;
          }
          curDraft.conflict = { ...buildConflictState(resolved, curDraft), requiresResolution: true };
          if (state.selectedReportId === scope.reportId) {
            // Reject poll responses started before this recovery was applied.
            state.pollDetailSeq += 1;
            if (resolved !== currentDetail) {
              state.detailData = resolved;
              state.lastSignatures.detail = JSON.stringify(resolved);
              state.lastSignatures.detailReportId = scope.reportId;
            }
            renderDetail(false);
          }
        } catch (_fetchErr) {
          if (recoveryNavSeq !== state.detailLoadSeq || recoveryDetail !== state.detailData || state.draftsByReport[scope.reportId] !== curDraft || curDraft.attemptId !== scope.attemptId) return;
          curDraft.conflict = {
            kind: 'server_state_unknown',
            serverReviewId: null,
            serverAttemptId: null,
            serverReview: null,
            reviewEligible: false,
            blockReason: null,
            fallbackMessage: err.detail || err.message,
          };
        }
      }
      if (state.selectedReportId === scope.reportId) {
        const liveRegion = document.querySelector('#detail [data-region="review"]');
        if (liveRegion && curDraft && state.detailData) {
          syncReviewFeedbackAndConflict(liveRegion, state.detailData, curDraft);
        }
        const conflictBox = document.querySelector('#review-conflict');
        const activeElement = document.activeElement;
        const liveSaveBtn = document.querySelector('#save-review-btn');
        if (conflictBox && !conflictBox.hidden && (activeElement === document.body ||
            (scope.hadSaveFocus && (activeElement === saveBtn || activeElement === liveSaveBtn)))) {
          conflictBox.focus({ preventScroll: true });
        }
      }
      return;
    }

    if (curDraft) {
      curDraft.dirty = true;
      const mapped = formatReviewError(err);
      curDraft.feedback = { kind: 'error', title: mapped.title, text: mapped.text };
    }
    if (state.selectedReportId === scope.reportId) {
      const liveRegion = document.querySelector('#detail [data-region="review"]');
      if (liveRegion && curDraft && state.detailData) {
        syncReviewFeedbackAndConflict(liveRegion, state.detailData, curDraft);
      }
      if (scope.hadSaveFocus && document.activeElement === document.body) {
        const liveSaveBtn = document.querySelector('#save-review-btn');
        if (liveSaveBtn && !liveSaveBtn.disabled) liveSaveBtn.focus({ preventScroll: true });
      }
    }
    return;
  }

  if (state.selectedReportId === scope.reportId && state.detailData?.report_id === scope.reportId) {
    const liveRegion = document.querySelector('#detail [data-region="review"]');
    const liveDraft = state.draftsByReport[scope.reportId];
    if (liveRegion && liveDraft) {
      syncReviewFeedbackAndConflict(liveRegion, state.detailData, liveDraft);
    }
  }
  showToast('Tinjauan tersimpan');
  try {
    await refreshWorkspace(false, false);
  } catch (_refreshErr) {
    showToast('Tinjauan tersimpan, tetapi antrean gagal diperbarui. Tekan Muat ulang untuk mencoba lagi.', 'error');
  }
  if (state.selectedReportId === scope.reportId) {
    await loadDetail(scope.reportId, false, false);
    if (scope.hadSaveFocus && document.activeElement === document.body) {
      const liveSaveBtn = document.querySelector('#save-review-btn');
      if (liveSaveBtn && !liveSaveBtn.disabled) liveSaveBtn.focus({ preventScroll: true });
    }
  }
}


const DISPOSITION_OPTIONS = [
  ['confirmed', 'Ada dugaan terkonfirmasi', 'Ada lubang jalan yang terlihat pada video.'],
  ['no_confirmed_finding', 'Tidak ada dugaan terkonfirmasi', 'Tidak ada lubang yang terkonfirmasi. Ini bukan bukti ruas bebas lubang.'],
  ['needs_further_inspection', 'Perlu pemeriksaan lanjutan', 'Hasil belum cukup untuk memutuskan; perlu inspeksi manual.'],
];

function renderReviewRegion(reviewRegion, data, draft) {
  if (!data.review_eligible) {
    const blockedSig = JSON.stringify({
      reportId: data.report_id,
      eligible: false,
      reason: data.review_block_reason,
      hasConflict: Boolean(draft.conflict),
    });
    if (reviewRegion.dataset.formReportId === '' && reviewRegion.dataset.blockedSig === blockedSig) {
      syncReviewFeedbackAndConflict(reviewRegion, data, draft);
      return;
    }
    reviewRegion.dataset.formReportId = '';
    reviewRegion.dataset.blockedSig = blockedSig;
    reviewRegion.textContent = '';

    const conflictEl = el('div', 'message message-warn conflict-alert', '');
    conflictEl.id = 'review-conflict';
    conflictEl.setAttribute('role', 'alert');
    conflictEl.tabIndex = -1;
    conflictEl.hidden = true;
    reviewRegion.appendChild(conflictEl);

    const blocked = el('div', 'empty-state');
    blocked.dataset.focusKey = 'review-locked';
    blocked.tabIndex = -1;
    blocked.append(
      el('strong', '', 'Tinjauan tersedia setelah AI selesai'),
      el('p', '', data.review_block_reason === 'retry or processing in progress'
        ? 'Pemrosesan atau percobaan ulang masih berlangsung. Form terbuka setelah hasil terbaru terpublikasi.'
        : 'Form terbuka otomatis saat hasil AI siap.'),
    );
    reviewRegion.appendChild(blocked);

    const revMsg = el('div', 'message', '');
    revMsg.id = 'review-feedback';
    revMsg.setAttribute('role', 'status');
    revMsg.setAttribute('aria-live', 'polite');
    revMsg.tabIndex = -1;
    revMsg.hidden = true;
    reviewRegion.appendChild(revMsg);

    syncReviewFeedbackAndConflict(reviewRegion, data, draft);
    return;
  }

  // Keep #review-form controls mounted for the same report so active typing/focus survives polls.
  const existingForm = reviewRegion.querySelector('#review-form');
  if (existingForm && reviewRegion.dataset.formReportId === data.report_id) {
    if (!draft.dirty) {
      const checked = existingForm.querySelector('input[name="disposition"]:checked');
      if (!checked || checked.value !== draft.disposition) {
        const target = existingForm.querySelector(`input[name="disposition"][value="${draft.disposition}"]`);
        if (target) target.checked = true;
      }
      const noteArea = reviewRegion.querySelector('#review-note');
      if (noteArea && noteArea.value !== draft.note) {
        noteArea.value = draft.note;
      }
    }
    syncReviewFeedbackAndConflict(reviewRegion, data, draft);
    return;
  }

  reviewRegion.dataset.formReportId = data.report_id;
  reviewRegion.dataset.blockedSig = '';
  reviewRegion.textContent = '';

  const conflictEl = el('div', 'message message-warn conflict-alert', '');
  conflictEl.id = 'review-conflict';
  conflictEl.setAttribute('role', 'alert');
  conflictEl.tabIndex = -1;
  conflictEl.hidden = true;
  reviewRegion.appendChild(conflictEl);

  const revForm = document.createElement('form');
  revForm.id = 'review-form';

  const group = document.createElement('fieldset');
  group.className = 'disposition-group';
  group.appendChild(el('legend', '', 'Keputusan verifikasi video'));
  for (const [val, title, desc] of DISPOSITION_OPTIONS) {
    const option = el('label', 'disposition-option');
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'disposition';
    radio.value = val;
    radio.checked = draft.disposition === val;
    radio.dataset.focusKey = `review-disposition:${val}`;
    option.append(radio, el('span', 'opt-title', title), el('span', 'opt-desc', desc));
    group.appendChild(option);
  }

  const noteLabel = el('label', 'note-label', 'Catatan pemeriksa (opsional)');
  noteLabel.htmlFor = 'review-note';
  const noteArea = document.createElement('textarea');
  noteArea.id = 'review-note';
  noteArea.rows = 3;
  noteArea.maxLength = 2000;
  noteArea.placeholder = 'Catat temuan benar/salah atau tindak lanjut inspeksi manual';
  noteArea.dataset.focusKey = 'review-note';
  noteArea.value = draft.note;

  const syncDraft = () => {
    const curDraft = state.draftsByReport[data.report_id];
    if (!curDraft) return;
    const checked = revForm.querySelector('input[name="disposition"]:checked');
    curDraft.disposition = checked ? checked.value : curDraft.disposition;
    curDraft.note = noteArea.value;
    markDraftDirty(data.report_id);
    syncReviewFeedbackAndConflict(reviewRegion, state.detailData || data, curDraft);
  };
  group.addEventListener('change', syncDraft);
  noteArea.addEventListener('input', syncDraft);

  const revMsg = el('div', 'message', '');
  revMsg.id = 'review-feedback';
  revMsg.setAttribute('role', 'status');
  revMsg.setAttribute('aria-live', 'polite');
  revMsg.tabIndex = -1;
  revMsg.hidden = true;

  const saveBtn = el('button', '', 'Simpan tinjauan');
  saveBtn.id = 'save-review-btn';
  saveBtn.type = 'submit';
  saveBtn.dataset.focusKey = 'save-review-btn';

  revForm.append(group, noteLabel, noteArea, saveBtn, revMsg);
  revForm.addEventListener('submit', (ev) => {
    ev.preventDefault();
    submitReviewForReport(data.report_id, saveBtn);
  });
  reviewRegion.appendChild(revForm);
  syncReviewFeedbackAndConflict(reviewRegion, data, draft);
}

function renderHistoryRegion(historyRegion, data, selectedAttempt) {
  const activeId = selectedAttempt ? selectedAttempt.attempt_id : null;
  const histSig = JSON.stringify({
    reportId: data.report_id,
    attempts: data.attempts,
    activeAttemptId: activeId,
    reviewHistory: data.review_history,
  });
  if (historyRegion.dataset.renderSig === histSig) return;

  const focusSnap = captureFocusState(historyRegion);
  historyRegion.textContent = '';

  historyRegion.appendChild(el('h3', '', `Riwayat percobaan (${data.attempts.length})`));
  if (data.attempts.length === 0) {
    historyRegion.appendChild(el('p', 'hint', 'Belum ada percobaan untuk laporan ini.'));
  } else {
    const attHist = el('ul', 'history-list');
    for (const att of [...data.attempts].reverse()) {
      const li = el('li', 'history-item');
      const head = el('div', '', `${att.attempt_id.slice(0, 12)} · ${STATUS_LABELS[att.status] || att.status} · Selesai: ${formatWib(att.finished_at || att.started_at)} · Deteksi: ${att.detections.length}`);
      const isViewing = att.attempt_id === activeId;
      const viewAttBtn = el('button', 'link-button', isViewing ? 'Sedang ditampilkan' : 'Lihat versi percobaan ini');
      viewAttBtn.type = 'button';
      viewAttBtn.dataset.focusKey = `attempt:${att.attempt_id}`;
      viewAttBtn.setAttribute('aria-pressed', isViewing ? 'true' : 'false');
      viewAttBtn.addEventListener('click', () => {
        state.activeAttemptId = att.attempt_id;
        state.activeFrameIndex = 0;
        const curData = state.detailData;
        const curDraft = curData ? state.draftsByReport[curData.report_id] : null;
        if (!curData || !curDraft) return;
        const detail = document.querySelector('#detail');
        if (!detail) return;
        const regions = ensureDetailRegions(detail);
        const nextSelectedAttempt = getSelectedAttempt(curData);
        renderResultsRegion(regions.results, curData, nextSelectedAttempt, curDraft);
        renderHistoryRegion(regions.history, curData, nextSelectedAttempt);
      });
      li.append(head, viewAttBtn);
      attHist.appendChild(li);
    }
    historyRegion.appendChild(attHist);
  }

  historyRegion.appendChild(el('h3', '', `Riwayat tinjauan (${data.review_history.length})`));
  if (data.review_history.length === 0) {
    historyRegion.appendChild(el('p', 'hint', 'Belum ada catatan tinjauan manusia.'));
  } else {
    const revHist = el('ul', 'history-list');
    for (const rev of [...data.review_history].reverse()) {
      const li = el('li', 'history-item');
      const summary = el('strong', '', `${REVIEW_LABELS[rev.disposition] || rev.disposition} · ${rev.reviewer} · ${formatWib(rev.reviewed_at)}`);
      const sub = el('p', 'hint', `Percobaan: ${rev.attempt_id.slice(0, 12)}${rev.note ? ` · Catatan: ${rev.note}` : ''}`);
      li.append(summary, sub);
      const judgKeys = Object.keys(rev.detection_judgments || {});
      if (judgKeys.length > 0) {
        const jSummary = judgKeys.map((k) => `${k.slice(-6)}: ${JUDGMENT_LABELS[rev.detection_judgments[k]] || rev.detection_judgments[k]}`).join(', ');
        li.appendChild(el('p', 'hint', `Penandaan kotak: ${jSummary}`));
      }
      revHist.appendChild(li);
    }
    historyRegion.appendChild(revHist);
  }

  historyRegion.dataset.renderSig = histSig;
  restoreFocusState(historyRegion, focusSnap);
}


function countFilter(value) {
  return state.reports.filter((r) => reportMatchesFilter(r, value)).length;
}

function openFirstInFilter(value) {
  setFilter(value);
  const first = state.reports.find((r) => reportMatchesFilter(r, value));
  if (first) openReportFromUi(first.id, `[data-focus-key="inbox-detail:${first.id}"]`, null);
}

// Panel kanan saat belum ada laporan terbuka: tunjukkan satu langkah berikutnya yang jelas.
function renderStageGuide(region) {
  region.textContent = '';
  region.className = 'stage-guide';
  const rawProgress = getBatchProgress();
  const progress = rawProgress && rawProgress.done < rawProgress.total ? rawProgress : null;
  const queued = getEligibleSelected().length;
  const counts = {
    pending: countFilter('pending'),
    processing: countFilter('processing'),
    to_review: countFilter('to_review'),
    done: countFilter('done'),
  };
  let title;
  let body;
  let ctaLabel = null;
  let ctaAction = null;
  if (state.reports.length === 0) {
    title = 'Belum ada laporan masuk';
    body = 'Laporan video dari halaman Masyarakat akan muncul di tahap 1.';
  } else if (progress) {
    title = `AI sedang memproses ${progress.done} dari ${progress.total} laporan`;
    body = 'Anda bisa menunggu di sini. Hasil yang selesai otomatis pindah ke tahap Tinjau hasil.';
    if (state.filter !== 'processing') { ctaLabel = 'Lihat progres'; ctaAction = () => setFilter('processing'); }
  } else if (counts.to_review > 0) {
    title = `${counts.to_review} hasil AI menunggu keputusan Anda`;
    body = 'Buka laporan, periksa kotak deteksi pada frame bukti, lalu simpan keputusan.';
    ctaLabel = 'Mulai meninjau';
    ctaAction = () => openFirstInFilter('to_review');
  } else if (queued > 0) {
    title = `${queued} laporan siap diproses AI`;
    body = 'Laporan yang dicentang akan diperiksa model satu frame per detik.';
    ctaLabel = `Proses ${queued} laporan`;
    ctaAction = () => { const b = document.querySelector('#start-batch-btn'); if (b && !b.disabled) b.click(); };
  } else if (counts.pending > 0) {
    title = `${counts.pending} laporan baru belum diproses`;
    body = 'Tonton videonya dulu bila ragu. Laporan yang tidak layak bisa ditolak dari detail.';
    ctaLabel = 'Buka laporan pertama';
    ctaAction = () => openFirstInFilter('pending');
  } else {
    title = 'Semua laporan sudah ditangani';
    body = 'Tidak ada laporan yang menunggu. Laporan baru akan muncul di tahap 1.';
  }
  const heading = el('h2', '', title);
  heading.id = 'detail-heading';
  region.append(heading, el('p', 'guide-body', body));
  if (ctaLabel) {
    const cta = el('button', 'guide-cta', ctaLabel);
    cta.type = 'button';
    cta.dataset.focusKey = 'guide-cta';
    cta.addEventListener('click', ctaAction);
    region.appendChild(cta);
  }
}

function getReviewQueueNeighbors(reportId) {
  const list = state.reports.filter((r) => reportMatchesFilter(r, state.filter));
  const idx = list.findIndex((r) => r.id === reportId);
  const next = idx >= 0 ? list[idx + 1] : list[0];
  return { idx, total: list.length, next: next && next.id !== reportId ? next : null };
}

// Setelah keputusan tersimpan: tawarkan laporan berikutnya yang masih perlu ditinjau.
function renderNextBar(detail, data) {
  let bar = detail.querySelector('.detail-next-bar');
  if (!bar) {
    bar = el('div', 'detail-next-bar');
    bar.setAttribute('role', 'status');
    detail.appendChild(bar);
  }
  const reviewed = data.review_history.length > 0;
  const remaining = state.reports.filter((r) => r.id !== data.report_id && reportMatchesFilter(r, 'to_review'));
  const sig = JSON.stringify([data.report_id, reviewed, remaining.map((r) => r.id)]);
  if (bar.dataset.renderSig === sig) return;
  bar.dataset.renderSig = sig;
  bar.textContent = '';
  if (!reviewed) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  if (remaining.length === 0) {
    bar.append(el('strong', '', 'Keputusan tersimpan.'), el('span', '', ' Semua hasil AI sudah ditinjau.'));
    return;
  }
  bar.append(el('strong', '', 'Keputusan tersimpan.'), el('span', '', ` ${remaining.length} laporan lain menunggu tinjauan.`));
  const nextBtn = el('button', 'next-review-btn', 'Tinjau laporan berikutnya');
  nextBtn.type = 'button';
  nextBtn.dataset.focusKey = 'next-review';
  nextBtn.addEventListener('click', () => {
    if (state.filter !== 'to_review') { state.filter = 'to_review'; state.inboxPage = 1; }
    openReportFromUi(remaining[0].id, '[data-focus-key="next-review"]', null);
  });
  bar.appendChild(nextBtn);
}

// Saat ada hasil AI, bukti frame + keputusan kotak tampil dulu; video asli menjadi pendukung di bawahnya.
// Node video hanya dipindah saat mode berubah (bukan tiap polling) agar pemutaran tidak terganggu.
function placeVideoRegion(detail, regions, selectedAttempt) {
  const reviewLayout = Boolean(selectedAttempt && selectedAttempt.status === 'succeeded' && selectedAttempt.detections.length > 0);
  detail.dataset.layout = reviewLayout ? 'review' : 'watch';
  const anchor = reviewLayout ? regions.review : regions.actions;
  if (regions.video.nextElementSibling !== anchor) detail.insertBefore(regions.video, anchor);
  let label = regions.video.querySelector('.video-label');
  if (!label) {
    label = el('h3', 'video-label', '');
    regions.video.insertBefore(label, regions.video.firstChild);
  }
  label.textContent = reviewLayout ? 'Video asli' : '';
  label.hidden = !reviewLayout;
}

function renderDetail(focusPanel = false) {
  const detail = document.querySelector('#detail');
  if (!detail) return;
  const regions = ensureDetailRegions(detail);

  const layoutEl = document.querySelector('.admin-layout');
  if (layoutEl) layoutEl.dataset.detail = state.detailData ? 'open' : 'none';
  if (!state.detailData) {
    const staleBar = detail.querySelector('.detail-next-bar');
    if (staleBar) staleBar.hidden = true;
    renderStageGuide(regions.empty);
    regions.empty.hidden = false;
    for (const name of DETAIL_CONTENT_REGIONS) {
      regions[name].hidden = true;
    }
    return;
  }

  regions.empty.hidden = true;
  regions.empty.textContent = '';
  regions.empty.classList.remove('empty-state');
  for (const name of DETAIL_CONTENT_REGIONS) {
    regions[name].hidden = false;
  }

  const data = state.detailData;
  const draft = ensureDraft(data);
  const selectedAttempt = getSelectedAttempt(data);

  renderHeaderRegion(regions.header, data);
  renderVideoRegion(regions.video, data);
  placeVideoRegion(detail, regions, selectedAttempt);
  renderActionsRegion(regions.actions, data);
  renderTabsRegion(regions.tabs, data, selectedAttempt);
  renderResultsRegion(regions.results, data, selectedAttempt, draft);
  renderReviewRegion(regions.review, data, draft);
  renderHistoryRegion(regions.history, data, selectedAttempt);
  applyTabState();
  renderNextBar(detail, data);

  if (focusPanel) {
    document.querySelector('.admin-layout').classList.add('detail-open');
    renderInbox();
    if (state.moveFocusToDetail) detail.focus();
    state.moveFocusToDetail = false;
  }
}

// Desktop: tutup laporan dan kembali ke panduan langkah berikutnya. Draf tetap tersimpan per laporan.
function closeDetailPanel() {
  const video = document.querySelector('#detail video.media-player');
  if (video && !video.paused) video.pause();
  state.selectedReportId = null;
  state.detailData = null;
  state.detailLoadSeq += 1;
  state.pollDetailSeq += 1;
  state.lastSignatures.detail = null;
  state.lastSignatures.detailReportId = null;
  try {
    const url = new URL(window.location.href);
    url.searchParams.delete('laporan');
    window.history.replaceState(null, '', url);
  } catch (_err) {
    // History API can be unavailable in restricted contexts.
  }
  renderDetail(false);
  renderInbox();
}

function syncReportUrl(reportId) {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set('laporan', reportId);
    window.history.replaceState(null, '', url);
  } catch (_err) {
    // History API can be unavailable in restricted contexts.
  }
}

async function loadDetail(reportId, focusPanel = false, fromPoll = false, options = {}) {
  let seqToken;
  let navAtStart;
  const acknowledgedAtStart = state.acknowledgedSaveByReport.get(reportId);
  const prevReportId = state.selectedReportId;
  if (!fromPoll) {
    // Update selection synchronously before await so concurrent polls abort cleanly.
    state.selectedReportId = reportId;
    syncReportUrl(reportId);
    if (prevReportId !== reportId) {
      state.lastSignatures.detail = null;
      state.lastSignatures.detailReportId = null;
    }
    seqToken = ++state.detailLoadSeq;
    state.pollDetailSeq += 1;
  } else {
    if (state.selectedReportId !== reportId) return;
    navAtStart = state.detailLoadSeq;
    seqToken = ++state.pollDetailSeq;
  }

  try {
    const data = await apiJson(`/admin/reports/${reportId}/results`);
    // A read started before an acknowledged save can carry an older review.
    if (state.acknowledgedSaveByReport.get(reportId) !== acknowledgedAtStart) return;
    if (!fromPoll) {
      if (seqToken !== state.detailLoadSeq || state.selectedReportId !== reportId) return;
    } else if (navAtStart !== state.detailLoadSeq || seqToken !== state.pollDetailSeq || state.selectedReportId !== reportId) {
      return;
    }

    const detailSig = JSON.stringify(data);
    const sameDisplayedReport = Boolean(state.detailData && state.detailData.report_id === reportId);
    if (fromPoll && sameDisplayedReport && state.lastSignatures.detailReportId === reportId && detailSig === state.lastSignatures.detail) {
      return;
    }

    if (options.discardDraft && state.draftsByReport[reportId] === options.discardDraft && options.discardDraft.editGeneration === options.generation) {
      options.discardDraft.dirty = false;
      options.discardDraft.conflict = null;
      options.discardDraft.feedback = null;
      options.discardDraft.editGeneration += 1;
    }
    state.detailData = data;
    state.lastSignatures.detail = detailSig;
    state.lastSignatures.detailReportId = reportId;

    if (!sameDisplayedReport) {
      state.activeAttemptId = data.current_result ? data.current_result.attempt_id : null;
      state.activeFrameIndex = 0;
      state.activeTab = 'results';
      const detailEl = document.querySelector('#detail');
      if (detailEl) detailEl.scrollTop = 0;
    }

    ensureDraft(data, { fromPoll });
    renderDetail(focusPanel);
  } catch (err) {
    if (state.acknowledgedSaveByReport.get(reportId) !== acknowledgedAtStart) return;
    if (fromPoll && (navAtStart !== state.detailLoadSeq || seqToken !== state.pollDetailSeq)) return;
    if (!fromPoll && seqToken !== state.detailLoadSeq) return;
    if (!fromPoll && state.detailData && state.detailData.report_id !== reportId) {
      state.detailData = null;
      state.activeAttemptId = null;
      state.activeFrameIndex = 0;
      renderDetail(false);
    }
    showInboxFeedback(`Gagal memuat detail laporan: ${err.detail || err.message}`);
  }
}

function scheduleNextPoll(delayMs = 1000) {
  if (state.pollTimer) return;
  state.pollTimer = window.setTimeout(async () => {
    state.pollTimer = null;
    try {
      await refreshWorkspace(true, true);
    } catch (err) {
      state.pollErrors += 1;
      if (state.pollErrors < 5 && state.batches && state.batches.active_batch_id) {
        scheduleNextPoll(1500);
      } else {
        showInboxFeedback(`Pembaruan status batch otomatis terhenti: ${err.detail || err.message}. Tekan Muat ulang untuk mencoba lagi.`);
      }
    }
  }, delayMs);
}

async function refreshWorkspace(keepDetail = true, fromPoll = false) {
  const wsSeq = ++state.workspaceSeq;
  const [reports, counters, batches, worker] = await Promise.all([
    apiJson('/admin/reports'),
    apiJson('/admin/counters'),
    apiJson('/admin/batches'),
    apiJson('/admin/worker/status'),
  ]);
  if (wsSeq !== state.workspaceSeq) return;
  state.pollErrors = 0;
  state.lastUpdated = Date.now();
  renderLastUpdated();

  const reportsSig = JSON.stringify(reports);
  const countersSig = JSON.stringify(counters);
  const batchesSig = JSON.stringify(batches);
  const workerSig = JSON.stringify(worker);

  state.reports = reports;
  state.counters = counters;
  state.batches = batches;
  state.worker = worker;

  if (state.filter === null) {
    // Buka tahap yang paling butuh perhatian.
    state.filter = ['to_review', 'pending', 'processing'].find((v) => countFilter(v) > 0) || 'all';
  }
  const activeNow = batches && batches.active_batch_id ? batches.active_batch_id : null;
  const runningNow = Boolean(getBatchProgress() && getBatchProgress().done < getBatchProgress().total);
  if (state.lastBatchActiveId && !runningNow && state.wasBatchRunning && state.filter === 'processing' && countFilter('to_review') > 0) {
    state.filter = 'to_review';
    state.inboxPage = 1;
    showToast(`AI selesai. ${countFilter('to_review')} laporan siap ditinjau.`);
  }
  state.lastBatchActiveId = activeNow;
  state.wasBatchRunning = runningNow;

  if (!fromPoll || workerSig !== state.lastSignatures.worker) {
    state.lastSignatures.worker = workerSig;
    renderWorkerBanner();
  }
  if (!fromPoll || countersSig !== state.lastSignatures.counters) {
    state.lastSignatures.counters = countersSig;
    renderCounters();
  }
  if (
    !fromPoll
    || reportsSig !== state.lastSignatures.reports
    || batchesSig !== state.lastSignatures.batches
    || workerSig !== state.lastSignatures.worker
  ) {
    state.lastSignatures.reports = reportsSig;
    renderInbox();
  }
  if (!fromPoll || batchesSig !== state.lastSignatures.batches) {
    state.lastSignatures.batches = batchesSig;
    renderBatchProgress();
  }

  if (keepDetail && state.selectedReportId) {
    await loadDetail(state.selectedReportId, false, fromPoll);
  }

  if (wsSeq !== state.workspaceSeq) return;
  const activeId = batches && batches.active_batch_id;
  if (activeId) {
    scheduleNextPoll(1000);
  }
}


function initWorkspace() {
  const workspace = document.querySelector('#admin-workspace');
  if (!workspace) return;

  const logoutBtn = document.querySelector('#logout-btn');
  if (logoutBtn) {
    logoutBtn.addEventListener('click', async () => {
      try {
        await apiJson('/auth/logout', { method: 'POST' });
      } catch (_err) {
        // Reload even on stale CSRF so server/client state resets cleanly.
      }
      setCsrfToken('');
      window.location.reload();
    });
  }

  initStatusStrip();
  initPagination();

  const selectAll = document.querySelector('#select-all');
  if (selectAll) {
    selectAll.addEventListener('change', async () => {
      const want = selectAll.checked;
      const targets = state.reports.filter(
        (r) => reportMatchesFilter(r, state.filter) && canToggleSelect(r) && (r.selection === 'selected') !== want,
      );
      if (targets.length === 0) {
        renderInbox();
        return;
      }
      state.bulkBusy = true;
      selectAll.disabled = true;
      showInboxFeedback('');
      let failures = 0;
      let firstError = null;
      for (const r of targets) {
        try {
          await apiJson(`/admin/reports/${r.id}/${want ? 'select' : 'deselect'}`, { method: 'POST' });
        } catch (err) {
          failures += 1;
          if (!firstError) firstError = err;
        }
      }
      state.bulkBusy = false;
      try {
        await refreshWorkspace();
      } catch (err) {
        showInboxFeedback(`Gagal memuat ulang data: ${err.detail || err.message}`);
      }
      if (failures > 0) {
        showInboxFeedback(`Gagal mengubah ${failures} dari ${targets.length} laporan: ${firstError.detail || firstError.message}`);
      } else {
        showToast(want ? `${targets.length} laporan dipilih` : 'Pilihan dibatalkan');
      }
    });
  }

  const refreshBtn = document.querySelector('#refresh-workspace-btn');
  if (refreshBtn) {
    refreshBtn.addEventListener('click', () => refreshWorkspace(true).catch((e) => showInboxFeedback(e.message)));
  }

  const startBatchBtn = document.querySelector('#start-batch-btn');
  if (startBatchBtn) {
    startBatchBtn.addEventListener('click', () => {
      showInboxFeedback('');
      const count = getEligibleSelected().length;
      if (count === 0) return;
      openConfirmDialog({
        title: `Proses ${count} laporan dengan AI?`,
        body: 'Pilihan tidak dapat diubah selama batch berjalan.',
        confirmLabel: `Proses ${count} laporan`,
        origin: startBatchBtn,
        onConfirm: async () => {
          await apiJson('/admin/batches/start', { method: 'POST' });
          if (state.filter === 'pending') {
            state.filter = 'processing';
            state.inboxPage = 1;
          }
          await refreshWorkspace(true);
          showToast('Batch dimulai');
        },
      });
    });
  }

  // Statistics popover: close on outside click and Escape.
  const stats = document.querySelector('#counters-section');
  if (stats) {
    document.addEventListener('click', (event) => {
      if (stats.open && !stats.contains(event.target)) stats.open = false;
    });
    stats.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && stats.open) {
        stats.open = false;
        const summary = stats.querySelector('summary');
        if (summary) summary.focus();
      }
    });
  }

  // Keyboard: arrow keys move through the report list; Escape leaves detail on narrow screens.
  const inbox = document.querySelector('#inbox');
  if (inbox) {
    inbox.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      const current = event.target.closest ? event.target.closest('.report-open') : null;
      if (!current) return;
      const items = Array.from(inbox.querySelectorAll('.report-open'));
      const next = items[items.indexOf(current) + (event.key === 'ArrowDown' ? 1 : -1)];
      if (next) {
        event.preventDefault();
        next.focus();
      }
    });
  }
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    const layout = document.querySelector('.admin-layout');
    if (layout && layout.classList.contains('detail-open') && isSinglePane()) {
      const back = document.querySelector('#detail [data-back]');
      if (back) back.click();
    }
  });

  window.setInterval(renderLastUpdated, 10000);

  // Restore the selected report from the URL (?laporan=ID) so links and refreshes keep context.
  let initialReport = null;
  try {
    initialReport = new URL(window.location.href).searchParams.get('laporan');
  } catch (_err) {
    initialReport = null;
  }
  if (initialReport) {
    state.selectedReportId = initialReport;
    if (isSinglePane()) document.querySelector('.admin-layout').classList.add('detail-open');
  }

  refreshWorkspace(true).catch((err) => {
    const inboxEl = document.querySelector('#inbox');
    if (inboxEl) {
      inboxEl.textContent = '';
      const errBox = el('div', 'state');
      errBox.append(
        el('strong', '', 'Gagal memuat data ruang kerja'),
        el('p', '', err.detail || err.message),
      );
      inboxEl.appendChild(errBox);
    }
    showInboxFeedback(`Gagal memuat data admin: ${err.detail || err.message}`);
  });
}

initLoginForm();
initWorkspace();
