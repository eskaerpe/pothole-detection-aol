from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text()


def test_admin_redesign_workspace_contract():
    template = _read('app/templates/admin.html')
    script = _read('app/static/admin.js')
    styles = _read('app/static/admin-redesign.css')
    assert 'Tinjauan laporan' in template
    assert '/static/admin-redesign.css' in template
    assert 'id="status-strip"' in template
    assert 'class="stats-menu"' in template
    assert 'id="toast-region"' in template
    assert 'Kembali ke daftar' in script
    assert "row.classList.toggle('is-active'" in script
    assert 'max-width: 899px' in styles
    assert '.admin-layout.detail-open .admin-primary-column' in styles
    assert 'prefers-reduced-motion' in styles


def test_master_detail_tabs_and_whole_row_click():
    script = _read('app/static/admin.js')
    assert "setAttribute('role', 'tablist')" in script
    assert "setAttribute('role', 'tab')" in script
    assert "'report-open'" in script
    assert "'Lihat detail'" not in script
    assert "syncReportUrl(" in script
    assert "searchParams.get('laporan')" in script


def test_detail_rejection_and_status_strip_filters():
    template = _read('app/templates/admin.html')
    script = _read('app/static/admin.js')
    assert "function openRejectDialog(" in script
    assert "showModal()" in script
    assert "REJECT_PRESETS" in script
    assert "data-status-filter" in script
    assert "inbox-reject-toggle" not in script
    assert 'id="status-filter"' not in template


def test_batch_toolbar_confirms_before_processing():
    template = _read('app/templates/admin.html')
    script = _read('app/static/admin.js')
    assert 'id="select-all"' in template
    assert 'function openConfirmDialog(' in script
    assert "`Proses ${selectedCount} laporan`" in script


def test_copy_uses_task_language_not_system_jargon():
    template = _read('app/templates/admin.html')
    script = _read('app/static/admin.js')
    for banned in ('Total attempt', 'Record kotak', 'Belum ada attempt', 'Riwayat attempt', 'Mode simulasi fixture'):
        assert banned not in script
        assert banned not in template
    assert 'Mode simulasi: hasil AI memakai data contoh' in template
    assert '02 /' not in template
    assert 'eyebrow' not in template


def test_flow_v2_stages_guide_and_single_review_view():
    template = _read('app/templates/admin.html')
    script = _read('app/static/admin.js')
    styles = _read('app/static/admin-redesign.css')
    # Empat tahap berurutan menggantikan 8 chip status.
    assert 'const STAGES = [' in script
    for label in ("'Pilih laporan'", "'Proses AI'", "'Tinjau hasil'", "'Selesai'"):
        assert label in script
    for value in ("'succeeded', 'AI selesai'", "['selected', 'Antre batch']", "['failed', 'Gagal']"):
        assert value not in script
    assert 'aria-label="Tahap kerja"' in template
    # Tahap bawaan dipilih dari pekerjaan yang paling mendesak, dan berpindah otomatis.
    assert "state.filter === null" in script
    assert "state.filter = 'processing'" in script
    assert 'siap ditinjau' in script
    # Panel kanan kosong menjadi panduan langkah berikutnya.
    assert 'function renderStageGuide(' in script
    assert "'Buka laporan pertama'" in script
    # Hasil AI dan keputusan dalam satu tab; riwayat terpisah.
    assert "const TAB_BUTTONS = ['results', 'history']" in script
    # Navigasi antrean tinjauan.
    assert "'Laporan berikutnya'" in script
    assert 'Tinjau laporan berikutnya' in script
    # Toolbar batch dan panel batch hanya tampil di tahap yang relevan.
    assert '[data-stage="processing"]' in styles
    assert 'data-batch-active' in template
    # Cache CSS/JS dibust agar browser tidak memakai berkas lama saat demo.
    assert 'admin.js?v=' in template and 'admin-redesign.css?v=' in template
    # Pemilih frame tetap: frame berdeteksi ditandai, target sentuh >= 44px.
    assert 'has-detections' in script and 'frameAutoPickKey' in script
    assert 'min-height: 44px; min-width: 44px' in styles
    assert 'data-level' not in styles


def test_antislop_audit_001_admin_changes():
    """Audit Anti-Slop 001: istilah teknis keluar dari teks utama, info tidak dobel, bukti dulu baru video."""
    root = Path(__file__).resolve().parents[1]
    script = (root / 'app/static/admin.js').read_text(encoding='utf-8')
    styles = (root / 'app/static/admin-redesign.css').read_text(encoding='utf-8')
    template = (root / 'app/templates/admin.html').read_text(encoding='utf-8')
    # Banner hanya untuk kondisi yang perlu tindakan; tidak ada "Mode detector: onnx_cpu" di teks utama.
    assert 'Mode detector:' not in template and 'Mode detector:' not in script
    assert "detector_mode in ('simulated_fixture', 'unconfigured')" in template
    # Ringkasan hasil tanpa ID internal percobaan.
    assert 'kotak deteksi pada percobaan' not in script
    assert 'kemungkinan lubang' in script
    # Panel panduan tanpa label kapital dan tanpa hitungan tahap ganda.
    assert 'guide-pipeline' not in script and 'guide-kicker' not in script
    # Tombol proses menyebut tindakannya; kosakata "batch" tidak tampil di tombol.
    assert 'Proses dengan AI' in template and 'Proses batch' not in template
    # Bukti dan keputusan kotak berdampingan; video asli dipindah ke bawah saat ada hasil.
    assert 'function placeVideoRegion(' in script and "'review-grid'" in script
    assert 'frames-toggle' in script
    # Skor model dijelaskan, kartu laporan cukup satu baris info.
    assert 'bukan kepastian ada lubang' in script
    assert "'report-sub', sub)" not in script
    assert 'aspect-ratio: 16 / 9' in styles

