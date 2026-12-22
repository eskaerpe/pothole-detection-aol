from app.publication_reconciliation import inventory_publication
from app.worker import BatchWorker
from app.storage_quota import QuotaUnavailable
from test_p06_pipeline_publication import _run, _setup, h264_video
from test_p06_worker_recovery import _make_config
from test_p06_pipeline_publication import SyntheticDetector

import pytest
from fastapi.testclient import TestClient
from app.auth import AuthConfig, hash_password
from app.main import create_app


def test_startup_report_includes_read_only_publication_inventory(monkeypatch, tmp_path):
    class Store:
        path = tmp_path / 'db'
        def reconcile_interrupted(self, **kwargs):
            return {'interrupted': 0}
    class Evidence:
        root = tmp_path
        max_bytes = 100
    class Runtime:
        evidence = Evidence()
    import threading
    worker = object.__new__(BatchWorker)
    worker.store = Store()
    worker.runtime = Runtime()
    worker._clock = None
    worker._run_lock = threading.Lock()
    monkeypatch.setattr('app.worker.combined_inventory', lambda *a, **kw: {'missing_evidence_references': []})
    marker = ('orphan',)
    monkeypatch.setattr('app.worker.inventory_publication', lambda *a: (marker, (), ()), raising=False)
    report = worker.recover_on_startup()
    assert report['publication_inventory']['orphan_bundles'] == marker


def test_real_startup_reports_retained_orphan_and_quota_counts_it(tmp_path, h264_video):
    store, runtime, root = _setup(tmp_path, h264_video)
    try:
        def crash():
            raise RuntimeError('injected crash after finalize')

        with pytest.raises(RuntimeError, match='injected crash'):
            _run(store, runtime, before_publish=crash)

        bundles = list((root / 'bundles').iterdir())
        assert len(bundles) == 1
        before = {p.name: p.read_bytes() for p in bundles[0].iterdir()}
        assert before
        worker = BatchWorker(store, runtime, SyntheticDetector(), _make_config())
        report = worker.recover_on_startup()
        assert report['publication_inventory']['orphan_bundles'] == (bundles[0].name,)
        assert {p.name: p.read_bytes() for p in bundles[0].iterdir()} == before
        usage_with_orphan = runtime.quota._usage()
        orphan_bytes = sum(map(len, before.values()))
        assert orphan_bytes > 0
        assert usage_with_orphan >= orphan_bytes
        # A reservation that would fit without the orphan is denied while it exists.
        reserve_size = runtime.quota.max_bytes - usage_with_orphan + 1
        assert 0 < reserve_size <= runtime.quota.max_bytes - (usage_with_orphan - orphan_bytes)
        with pytest.raises(QuotaUnavailable):
            with runtime.quota.reserve(reserve_size):
                pass
    finally:
        runtime.close()


def test_application_lifespan_restart_reports_orphan_without_modifying_it(tmp_path, h264_video):
    store, runtime, root = _setup(tmp_path, h264_video)
    try:
        def crash():
            raise RuntimeError('injected crash after finalize')

        with pytest.raises(RuntimeError, match='injected crash'):
            _run(store, runtime, before_publish=crash)
        bundles = list((root / 'bundles').iterdir())
        assert len(bundles) == 1
        before = {p.name: p.read_bytes() for p in bundles[0].iterdir()}
        assert before
    finally:
        runtime.close()

    app = create_app(tmp_path / 'db.sqlite', root,
                     AuthConfig(hash_password('admin-pass'), secure_cookie=False),
                     max_upload_bytes=100_000, max_storage_bytes=400_000,
                     detector_adapter=SyntheticDetector(), processing_config=_make_config())
    with TestClient(app):
        report = app.state.batch_worker.last_recovery_report
        assert report['publication_inventory']['orphan_bundles'] == (bundles[0].name,)
        assert {p.name: p.read_bytes() for p in bundles[0].iterdir()} == before


def test_application_lifespan_fails_closed_when_publication_inventory_fails(tmp_path, monkeypatch):
    import app.worker as worker_module

    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    app = create_app(tmp_path / 'db.sqlite', root,
                     AuthConfig(hash_password('admin-pass'), secure_cookie=False),
                     max_upload_bytes=100_000, max_storage_bytes=400_000,
                     detector_adapter=SyntheticDetector(), processing_config=_make_config())

    def fail_inventory(*args):
        raise OSError('injected inventory failure')

    monkeypatch.setattr(worker_module, 'inventory_publication', fail_inventory)
    with pytest.raises(OSError, match='injected inventory failure'):
        with TestClient(app):
            pytest.fail('application must not serve requests after inventory failure')
