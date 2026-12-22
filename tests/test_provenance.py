import pytest

from app.contracts import AttemptProvenance


def test_provenance_requires_explicit_immutable_identities():
    provenance = AttemptProvenance('report', 'batch', 'attempt', 'model', 'weights-sha256', 'config', 'dataset', 'every-30-frames')
    assert provenance.attempt_id == 'attempt'
    with pytest.raises(ValueError):
        AttemptProvenance('report', 'batch', 'attempt', '', 'weights', 'config', 'dataset', 'policy')
    with pytest.raises(ValueError):
        AttemptProvenance('report', 'batch', 'attempt', 'model', 'weights', 'config', None, 'policy')
