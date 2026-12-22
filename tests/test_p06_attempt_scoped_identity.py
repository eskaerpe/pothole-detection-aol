"""Regression: identical frame content in separate attempts has distinct IDs."""

from app.attempt_publication import AttemptBundleWriter


def test_identical_frame_evidence_is_attempt_scoped(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    ppm = b'P6\n1 1\n255\n\x01\x02\x03'
    with AttemptBundleWriter(root, 'first-attempt', max_bytes=1024) as first:
        first_ref = first.add_frame(ppm, frame_index=0)
    with AttemptBundleWriter(root, 'second-attempt', max_bytes=1024) as second:
        second_ref = second.add_frame(ppm, frame_index=0)
    assert first_ref != second_ref
