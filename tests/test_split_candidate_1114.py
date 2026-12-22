import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).parents[1]
path = ROOT / 'scripts' / 'build_split_candidate_1114.py'
spec = importlib.util.spec_from_file_location('candidate1114', path)
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)


@pytest.fixture(scope='module')
def source_and_result():
    source = candidate.load_source(candidate.DEFAULT_SOURCE)
    return source, candidate.build(source)


def test_reproducible_and_group_safe(source_and_result):
    source, result = source_and_result
    candidate.verify(source, result, check_files=False)
    generated = (json.dumps(result, indent=2, sort_keys=True) + '\n').encode()
    published = (ROOT / 'docs' / 'teknis' / 'split-candidate-1114.json').read_bytes()
    assert generated == published
    assert hashlib.sha256(generated).hexdigest() == '8233fa698c8ae0c98ddc2091d34c18e5ae5a6aea69d6eb339b77308774ce334f'
    assert result['counts'] == {'train': 1114, 'valid': 181, 'test': 181}
    assert result['empty_counts'] == {'train': 91, 'valid': 30, 'test': 31}


@pytest.mark.parametrize('digest', ['0' * 64, None])
def test_invalid_source_manifest_digest_is_rejected(source_and_result, digest):
    source, result = copy.deepcopy(source_and_result)
    if digest is None:
        del result['source_manifest_sha256']
    else:
        result['source_manifest_sha256'] = digest
    with pytest.raises(ValueError, match='source manifest'):
        candidate.verify(source, result, check_files=False)


@pytest.mark.parametrize('damage', ['duplicate', 'counts', 'empty_counts', 'group', 'cross_source'])
def test_invalid_candidates_are_rejected(source_and_result, damage):
    source, result = copy.deepcopy(source_and_result)
    if damage == 'duplicate':
        result['items'][0] = copy.deepcopy(result['items'][1])
    elif damage == 'counts':
        result['counts']['train'] -= 1
    elif damage == 'empty_counts':
        result['empty_counts']['train'] -= 1
    elif damage == 'group':
        next(row for row in result['items'] if row['dataset'] == 'dataset3')['group'] = 'wrong'
    elif damage == 'cross_source':
        d2 = next(row for row in source['items'] if row['dataset'] == 'dataset2')
        d3 = next(row for row in source['items'] if row['dataset'] == 'dataset3')
        d2['dhash'] = d3['dhash']
    with pytest.raises(ValueError):
        candidate.verify(source, result, check_files=False)


@pytest.mark.parametrize('damage', ['counts', 'source_manifest_sha256'])
def test_optimized_python_rejects_invalid_candidate(damage):
    code = '''
import importlib.util
spec = importlib.util.spec_from_file_location('candidate', %r)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
source = m.load_source(m.DEFAULT_SOURCE)
result = m.build(source)
damage = %r
if damage == 'counts':
    result['counts']['train'] -= 1
else:
    result['source_manifest_sha256'] = '0' * 64
try:
    m.verify(source, result, check_files=False)
except ValueError:
    pass
else:
    raise SystemExit('invalid candidate accepted under -O')
''' % (str(path), damage)
    completed = subprocess.run([sys.executable, '-O', '-c', code], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_hash_mismatch_is_rejected(tmp_path):
    p = tmp_path / 'image'
    p.write_bytes(b'wrong')
    with pytest.raises(ValueError, match='hash mismatch'):
        candidate.verify_file(p, '0' * 64)
