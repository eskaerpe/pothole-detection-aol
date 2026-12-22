import pytest

from app.attempt_publication import BundleReader
from app.publication_reconciliation import inventory_publication
from app.video_evidence import VideoEvidenceError
from test_p06_pipeline_publication import h264_video, _setup, _run, SyntheticDetector


def test_failed_attempt_retains_manifest_backed_partial_frames(tmp_path, h264_video):
    store, runtime, root = _setup(tmp_path, h264_video)
    try:
        with pytest.raises(VideoEvidenceError):
            _run(store, runtime, adapter=SyntheticDetector(fail_on_index=2))
        binding = store.get_attempt_manifest('a1')
        assert binding is not None
        assert binding['files']
        assert not inventory_publication(root, store).orphan_bundles
        with BundleReader(root, binding['bundle_id'], max_bytes=runtime.evidence.max_bytes) as reader:
            for item in binding['files']:
                assert reader.read(item['file_id'], byte_length=item['byte_length'], sha256=item['sha256']).startswith(b'P6\n32 24\n255\n')
        with store.connect() as conn:
            assert conn.execute("SELECT status FROM attempts WHERE id='a1'").fetchone()[0] == 'failed'
            assert conn.execute("SELECT COUNT(*) FROM current_results").fetchone()[0] == 0
    finally:
        runtime.close()
