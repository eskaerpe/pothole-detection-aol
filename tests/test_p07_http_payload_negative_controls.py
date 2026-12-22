import inspect

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.batch_store import BatchStore
from app.contracts import NO_REVIEW_TOKEN
from test_p07_http_api_and_auth import _RouteFixtureDetector, _login, _make_app


TOKEN_FIELD = 'expected_review_id: str = Field(min_length=1, max_length=128)'


@pytest.mark.parametrize(
    ('case', 'change', 'value'),
    [
        ('omitted', (TOKEN_FIELD, 'expected_review_id: str | None = None'), ...),
        ('null_paired_with_blank_validator', (TOKEN_FIELD, 'expected_review_id: str | None = None'), None),
        ('empty_paired_with_blank_validator', (TOKEN_FIELD, 'expected_review_id: str = Field(min_length=0, max_length=128)'), ''),
        ('whitespace', ('if not value.strip():', 'if False:'), ' \t '),
        ('oversized', (TOKEN_FIELD, 'expected_review_id: str = Field(min_length=1, max_length=129)'), 'x' * 129),
        ('contradictory', ("if self.disposition == 'no_confirmed_finding' and self.detection_judgments:", 'if False:'), NO_REVIEW_TOKEN),
    ],
)
def test_payload_guards_kill_single_and_paired_mutants(tmp_path, monkeypatch, case, change, value):
    original = main.ReviewPayload
    source = inspect.getsource(original)
    before, after = change
    assert source.count(before) == 1
    namespace = vars(main).copy()
    source = source.replace(before, after, 1)
    if case in {'null_paired_with_blank_validator', 'empty_paired_with_blank_validator'}:
        # The blank validator independently masks the weakened type/length rule.
        assert source.count('if not value.strip():') == 1
        source = source.replace('if not value.strip():', 'if value is not None and value != "" and not value.strip():', 1)
    exec(compile(source, '<payload-mutant>', 'exec'), namespace)
    mutant = namespace['ReviewPayload']

    calls = []

    def accepting_store(self, *args, **kwargs):
        calls.append((args, kwargs))
        return {'accepted': True}

    monkeypatch.setattr(BatchStore, 'submit_review', accepting_store)
    payload = {'attempt_id': 'attempt', 'disposition': 'no_confirmed_finding'}
    if value is not ...:
        payload['expected_review_id'] = value
    if case == 'contradictory':
        payload['detection_judgments'] = {'detection': 'confirmed'}

    for model, expected_status in ((original, 422), (mutant, 201)):
        monkeypatch.setattr(main, 'ReviewPayload', model)
        app = _make_app(tmp_path / ('original' if model is original else 'mutant'), _RouteFixtureDetector())
        with TestClient(app) as client:
            headers = _login(client)
            before_calls = len(calls)
            response = client.post('/admin/reports/report/reviews', headers=headers, json=payload)
            assert response.status_code == expected_status, response.text
            assert len(calls) == before_calls + (model is mutant)
            if model is mutant:
                assert calls[-1][1]['expected_review_id'] == (None if value is ... else value)
                if case == 'contradictory':
                    assert calls[-1][1]['detection_judgments'] == {'detection': 'confirmed'}


def test_valid_payload_boundaries_reach_store(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(BatchStore, 'submit_review', lambda self, *args, **kwargs: calls.append(kwargs) or {'accepted': True})
    app = _make_app(tmp_path, _RouteFixtureDetector())
    with TestClient(app) as client:
        headers = _login(client)
        for token in ('x', 'x' * 128):
            response = client.post('/admin/reports/report/reviews', headers=headers, json={
                'attempt_id': 'attempt', 'disposition': 'no_confirmed_finding',
                'expected_review_id': token, 'detection_judgments': {'detection': 'false_positive'},
            })
            assert response.status_code == 201, response.text
        assert [call['expected_review_id'] for call in calls] == ['x', 'x' * 128]
