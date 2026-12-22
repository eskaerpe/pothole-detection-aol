#!/usr/bin/env python3
"""Build a metadata-only split candidate from the frozen integration manifest."""
import argparse
import collections
import hashlib
import itertools
import json
from pathlib import Path

DEFAULT_SOURCE = Path('/home/eska/output/pothole-preparation/autonomous-v2/integration/combined-v1/manifest.json')
SOURCE_SHA256 = 'eb4cac051bc034ae25bf3ae565f2e047d73f4d5e201761b9ed51c2a35b950648'
FIXED = {'G0001': 'train', 'G0011': 'valid', 'G0009': 'test', 'G0002': 'valid', 'G0004': 'train', 'G0007': 'train', 'G0010': 'train', 'G0005': 'test', 'G0003': 'train'}


def verify_file(path, expected):
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if digest != expected:
        raise ValueError(f'hash mismatch: {path}: {digest} != {expected}')


def load_source(path):
    verify_file(path, SOURCE_SHA256)
    return json.loads(Path(path).read_text(encoding='utf-8'))


def groups(items):
    rows = [x for x in items if x['dataset'] == 'dataset3']
    parent = {x['component']: x['component'] for x in rows}
    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x
    for a, b in itertools.combinations(rows, 2):
        if (int(a['dhash'], 16) ^ int(b['dhash'], 16)).bit_count() <= 4:
            x, y = find(a['component']), find(b['component'])
            parent[max(x, y)] = min(x, y)
    result = collections.defaultdict(list)
    for row in rows:
        result[find(row['component'])].append(row)
    return dict(result)


def build(source):
    items = source['items']
    grouped = groups(items)
    assignments = dict(FIXED)
    remaining = [k for k in sorted(grouped) if k not in assignments]
    targets = (181 - sum(len(grouped[k]) for k in FIXED if FIXED[k] == 'valid'), 181 - sum(len(grouped[k]) for k in FIXED if FIXED[k] == 'test'))
    # Deterministic dynamic programming; keep first path to each feasible pair.
    states = {(0, 0): ()}
    for k in remaining:
        n = len(grouped[k])
        next_states = {}
        for (a, b), path in states.items():
            for split, aa, bb in (('train', a, b), ('valid', a+n, b), ('test', a, b+n)):
                if aa <= targets[0] and bb <= targets[1]:
                    next_states.setdefault((aa, bb), path + (split,))
        states = next_states
    for k, split in zip(remaining, states[targets]):
        assignments[k] = split
    rows = [{'id': x['id'], 'dataset': x['dataset'], 'split': 'train', 'group': None} for x in items if x['dataset'] == 'dataset2']
    for k, members in grouped.items():
        rows.extend({'id': x['id'], 'dataset': x['dataset'], 'split': assignments[k], 'group': k} for x in members)
    rows.sort(key=lambda x: (x['dataset'], x['id']))
    by_id = {(x['dataset'], x['id']): x for x in items}
    counts = {s: sum(x['split'] == s for x in rows) for s in ('train', 'valid', 'test')}
    empties = {s: sum(x['split'] == s and by_id[(x['dataset'], x['id'])]['boxes'] == 0 for x in rows) for s in counts}
    return {'source_manifest_sha256': SOURCE_SHA256, 'counts': counts, 'empty_counts': empties, 'items': rows}


def verify(source, result, check_files=True):
    items = source['items']
    original = {(x['dataset'], x['id']): x for x in items}
    rows = result['items']
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(result.get('source_manifest_sha256') == SOURCE_SHA256, 'invalid source manifest digest')
    require(len(original) == len(items) == len(rows) == 1476, 'invalid item count or duplicate source IDs')
    require(set(original) == {(x['dataset'], x['id']) for x in rows}, 'candidate IDs differ from source')
    require(len({(x['dataset'], x['id']) for x in rows}) == len(rows), 'duplicate candidate IDs')
    lookup = {(x['dataset'], x['id']): x for x in rows}
    require(result['counts'] == {s: sum(x['split'] == s for x in rows) for s in ('train', 'valid', 'test')} == {'train': 1114, 'valid': 181, 'test': 181}, 'invalid split counts')
    require(result['empty_counts'] == {s: sum(x['split'] == s and original[(x['dataset'], x['id'])]['boxes'] == 0 for x in rows) for s in ('train', 'valid', 'test')} == {'train': 91, 'valid': 30, 'test': 31}, 'invalid empty-label counts')
    require(all(x['split'] == 'train' for x in rows if x['dataset'] == 'dataset2'), 'dataset2 must be train-only')
    for k, members in groups(items).items():
        require(len({lookup[(x['dataset'], x['id'])]['split'] for x in members}) == 1, f'group {k} spans splits')
        require(all(lookup[(x['dataset'], x['id'])]['group'] == k for x in members), f'incorrect group {k}')
    d2 = [x for x in items if x['dataset'] == 'dataset2']
    d3 = [x for x in items if x['dataset'] == 'dataset3']
    require(not any((int(a['dhash'],16) ^ int(b['dhash'],16)).bit_count() <= 4 for a in d2 for b in d3), 'cross-source dHash match')
    if check_files:
        for item in items:
            for kind in ('image', 'label'):
                verify_file(item['source_' + kind], item[kind + '_sha256'])
    return len(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('output exists; refusing to overwrite')
    source = load_source(args.source)
    result = build(source)
    verify(source, result)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps({'counts': result['counts'], 'empty_counts': result['empty_counts'], 'verified_files': 2 * len(result['items'])}))

if __name__ == '__main__':
    main()
