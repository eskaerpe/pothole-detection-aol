from pathlib import Path

from app.upload_reconciliation import combined_inventory
from test_p06_pipeline_publication import _run, _setup, h264_video


def test_published_bundle_evidence_is_not_reported_missing(tmp_path, h264_video):
    store, runtime, root = _setup(tmp_path, h264_video)
    try:
        _run(store, runtime)
        manifest = store.get_attempt_manifest('a1')
        assert manifest is not None
        refs = {item['file_id'] for item in manifest['files']}
        assert refs
        report = combined_inventory(root, store.path, max_evidence_bytes=runtime.evidence.max_bytes)
        assert not (refs & set(report['missing_evidence_references']))
        assert not (refs & set(report['corrupt_evidence_references']))
        files = manifest['files']
        missing, corrupt = files[0]['file_id'], files[1]['file_id']
        bundle = Path(root) / 'bundles' / manifest['bundle_id']
        (bundle / missing).unlink()
        target = bundle / corrupt
        data = target.read_bytes()
        target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        first = combined_inventory(root, store.path, max_evidence_bytes=runtime.evidence.max_bytes)
        second = combined_inventory(root, store.path, max_evidence_bytes=runtime.evidence.max_bytes)
        assert missing in first['missing_evidence_references']
        assert corrupt in first['corrupt_evidence_references']
        assert first == second
        assert target.is_file()
    finally:
        runtime.close()
