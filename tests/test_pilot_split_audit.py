import pytest

from app.pilot_split_audit import audit_split_leakage


def test_audit_reports_groups_and_identical_content_across_splits():
    records = [
        {'split': 'train', 'group': 'trip-a', 'sha256': 'a' * 64},
        {'split': 'train', 'group': 'trip-a', 'sha256': 'b' * 64},
        {'split': 'test', 'group': 'trip-a', 'sha256': 'c' * 64},
        {'split': 'test', 'group': 'trip-b', 'sha256': 'b' * 64},
    ]
    assert audit_split_leakage(records) == {
        'group_leaks': {'trip-a': ('test', 'train')},
        'content_leaks': {'b' * 64: ('test', 'train')},
    }


def test_audit_accepts_repeated_records_within_a_split():
    record = {'split': 'test', 'group': 'trip', 'sha256': '0' * 64}
    assert audit_split_leakage([record, record]) == {'group_leaks': {}, 'content_leaks': {}}


@pytest.mark.parametrize('record', [
    {},
    {'split': '', 'group': 'a', 'sha256': 'a' * 64},
    {'split': 'test', 'group': ' ', 'sha256': 'a' * 64},
    {'split': 'test', 'group': 'a', 'sha256': 'A' * 64},
    {'split': 'test', 'group': 'a', 'sha256': 'z' * 64},
    {'split': 'test', 'group': 'a', 'sha256': 'a' * 63},
    {'split': 'test', 'group': None, 'sha256': 'a' * 64},
])
def test_audit_rejects_incomplete_or_invalid_metadata(record):
    with pytest.raises(ValueError):
        audit_split_leakage([record])


def test_audit_rejects_empty_input_and_non_records():
    for records in ([], [None], 'test'):
        with pytest.raises(ValueError):
            audit_split_leakage(records)
