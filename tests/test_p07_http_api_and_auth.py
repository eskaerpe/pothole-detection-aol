import os
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthConfig, hash_password
from app.batch_store import BatchStore
from app.contracts import Detection, NO_REVIEW_TOKEN
from app.main import create_app
from app.worker import ProcessingConfig
from app.video_processing import VideoLimits


class _RouteFixtureDetector:
    simulated = True

    def __init__(self, *, mode_by_marker=None):
        # Maps video byte size or index behavior for deterministic fixture outputs.
        self.calls = 0
        self.mode = 'two_boxes'

    def detect(self, image):
        self.calls += 1
        if self.mode == 'empty':
            return []
        if self.mode == 'fail':
            raise RuntimeError('simulated detector failure')
        return [
            Detection(image.metadata, 'pothole', 0.91, (2, 2, 12, 12)),
            Detection(image.metadata, 'pothole', 0.62, (14, 4, 28, 20)),
        ]


@pytest.fixture
def h264_clip(tmp_path):
    path = tmp_path / 'clip.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
         'testsrc=size=32x24:rate=2:duration=2', '-c:v', 'libx264',
         '-threads', '1', '-pix_fmt', 'yuv420p', str(path)],
        check=True, timeout=15,
    )
    return path


def _make_app(tmp_path, detector, *, session_seconds=300, clock=None):
    cfg = ProcessingConfig(
        limits=VideoLimits(100_000, 10.0, 64, 64, 10, 1, 10.0),
        interval_seconds=2.0,
        max_source_frames=10,
        threshold=0.5,
        model_id='simulated-fixture',
        weights_id='simulated-none',
        config_id='p07-test-v1',
        dataset_id='none',
        sampling_policy='time-2.0s',
        auto_close_all_succeeded=True,
    )
    auth_kwargs = {'secure_cookie': False, 'session_seconds': session_seconds}
    app = create_app(
        tmp_path / 'db.sqlite',
        tmp_path / 'private',
        AuthConfig(hash_password('admin-secret'), **auth_kwargs),
        max_upload_bytes=100_000,
        max_storage_bytes=1_000_000,
        detector_adapter=detector,
        processing_config=cfg,
    )
    return app


def _upload(client, clip_bytes, road='Jalan P07'):
    resp = client.post(
        '/reports',
        headers={
            'X-Road-Location': road,
            'X-Observed-Date': '2026-11-30',
            'X-Consent': 'true',
            'Content-Type': 'video/mp4',
        },
        content=clip_bytes,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()['id']


def _login(client):
    resp = client.post(
        '/auth/login',
        json={'password': 'admin-secret'},
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert resp.status_code == 200, resp.text
    return {'X-CSRF-Token': resp.json()['csrf_token']}


def _wait_batch_done(client, batch_id):
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        st = client.get(f'/admin/batches/{batch_id}').json()
        if not st['active'] or (st['counts']['queued'] == 0 and st['counts']['processing'] == 0):
            return st
        time.sleep(0.05)
    raise AssertionError('batch did not finish in time')


def test_p07_negative_authorization_csrf_and_cross_entity_id_isolation(tmp_path, h264_clip):
    clip = h264_clip.read_bytes()
    detector = _RouteFixtureDetector()
    app = _make_app(tmp_path, detector)

    with TestClient(app) as client:
        r1 = _upload(client, clip, 'Jalan Satu')
        r2 = _upload(client, clip, 'Jalan Dua')

        # Anonymous requests rejected (401) across all admin read and mutation endpoints.
        for get_path in (
            '/admin/reports',
            '/admin/counters',
            '/admin/batches',
            '/admin/batches/missing-batch',
            '/admin/worker/status',
            f'/admin/reports/{r1}/results',
            f'/admin/reports/{r1}/media',
        ):
            assert client.get(get_path).status_code == 401
        for post_path, body in (
            (f'/admin/reports/{r1}/select', None),
            (f'/admin/reports/{r1}/deselect', None),
            (f'/admin/reports/{r1}/reject', {'reason': 'duplikat'}),
            (f'/admin/reports/{r1}/reviews', {'attempt_id': 'a1', 'disposition': 'confirmed', 'expected_review_id': NO_REVIEW_TOKEN}),
            ('/admin/batches/missing-batch/close', None),
        ):
            assert client.post(post_path, json=body).status_code == 401

        # Forged session cookie rejected.
        client.cookies.set('admin_session', 'forged-token-value')
        assert client.get('/admin/counters').status_code == 401
        client.cookies.clear()

        csrf = _login(client)
        # Authenticated session without CSRF or with wrong CSRF rejected (403).
        assert client.post(f'/admin/reports/{r1}/reject', json={'reason': 'duplikat'}).status_code == 403
        assert client.post(f'/admin/reports/{r1}/reject', json={'reason': 'duplikat'},
                           headers={'X-CSRF-Token': 'wrong-csrf'}).status_code == 403
        assert client.post(f'/admin/reports/{r1}/reviews',
                           json={'attempt_id': 'a1', 'disposition': 'confirmed', 'expected_review_id': NO_REVIEW_TOKEN}).status_code == 403
        assert client.post('/admin/batches/missing-batch/close').status_code == 403

        # Private no-store cache headers enforced on admin API responses.
        counters_resp = client.get('/admin/counters')
        assert 'no-store' in counters_resp.headers.get('cache-control', '')

        # Process both reports so each gets its own attempt, evidence_ref, and detections.
        assert client.post(f'/admin/reports/{r1}/select', headers=csrf).status_code == 200
        assert client.post(f'/admin/reports/{r2}/select', headers=csrf).status_code == 200
        b = client.post('/admin/batches/start', headers=csrf)
        assert b.status_code == 201
        _wait_batch_done(client, b.json()['batch_id'])

        res1 = client.get(f'/admin/reports/{r1}/results').json()
        res2 = client.get(f'/admin/reports/{r2}/results').json()
        att1 = res1['current_result']['attempt_id']
        att2 = res2['current_result']['attempt_id']
        ref1 = res1['current_result']['evidence_frames'][0]['evidence_ref']
        ref2 = res2['current_result']['evidence_frames'][0]['evidence_ref']
        det2 = res2['current_result']['detections'][0]['id']

        assert client.get(f'/admin/reports/{r1}/evidence/{ref1}').status_code == 200
        assert client.get(f'/admin/attempts/{att1}/evidence/{ref1}').status_code == 200

        # Already-succeeded report cannot be deselected after batch close.
        assert client.post(f'/admin/reports/{r1}/deselect', headers=csrf).status_code == 409

        # Swapped report/attempt/evidence IDs fail closed (404).
        assert client.get(f'/admin/reports/{r1}/evidence/{ref2}').status_code == 404
        assert client.get(f'/admin/attempts/{att1}/evidence/{ref2}').status_code == 404
        assert client.get('/admin/reports/unknown-report/results').status_code == 404

        # Swapped attempt_id or detection_id across reports rejected on review submission.
        swap_att = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={'attempt_id': att2, 'disposition': 'confirmed', 'expected_review_id': NO_REVIEW_TOKEN},
        )
        assert swap_att.status_code == 409
        swap_det = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'confirmed',
                'detection_judgments': {det2: 'confirmed'},
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert swap_det.status_code == 422

        # Logout invalidates session immediately.
        assert client.post('/auth/logout', headers=csrf).status_code == 204
        assert client.get('/admin/counters').status_code == 401
        assert client.get(f'/admin/reports/{r1}/evidence/{ref1}').status_code == 401


def test_p07_http_workflow_mixed_zero_failed_review_edit_restart_and_counters(tmp_path, h264_clip, monkeypatch):
    clip = h264_clip.read_bytes()
    detector = _RouteFixtureDetector()

    with TestClient(_make_app(tmp_path, detector)) as client:
        csrf = _login(client)
        r_mixed = _upload(client, clip, 'Jalan Campuran')
        r_zero = _upload(client, clip, 'Jalan Kosong')
        r_rej = _upload(client, clip, 'Jalan Ditolak')

        # Reject requires non-empty reason; deselect returns selected -> pending.
        assert client.post(f'/admin/reports/{r_rej}/reject', headers=csrf, json={'reason': '   '}).status_code == 422
        assert client.post(f'/admin/reports/{r_rej}/select', headers=csrf).status_code == 200
        assert client.post(f'/admin/reports/{r_rej}/deselect', headers=csrf).status_code == 200
        rej_resp = client.post(f'/admin/reports/{r_rej}/reject', headers=csrf, json={'reason': 'Lokasi di luar cakupan'})
        assert rej_resp.status_code == 200
        assert rej_resp.json()['selection'] == 'rejected'

        # Batch 1: r_mixed (two_boxes)
        assert client.post(f'/admin/reports/{r_mixed}/select', headers=csrf).status_code == 200
        b1 = client.post('/admin/batches/start', headers=csrf).json()['batch_id']
        _wait_batch_done(client, b1)

        # Batch 2: r_zero fails first (simulated fail), retries and succeeds with 0 boxes.
        detector.mode = 'fail'
        assert client.post(f'/admin/reports/{r_zero}/select', headers=csrf).status_code == 200
        b2 = client.post('/admin/batches/start', headers=csrf).json()['batch_id']
        st2 = _wait_batch_done(client, b2)
        assert st2['counts']['failed'] == 1
        failed_att_id = st2['items'][0]['latest_attempt_id']

        # Failed report cannot be reviewed.
        assert client.post(
            f'/admin/reports/{r_zero}/reviews', headers=csrf,
            json={'attempt_id': failed_att_id, 'disposition': 'no_confirmed_finding', 'expected_review_id': NO_REVIEW_TOKEN},
        ).status_code == 409

        # Retry r_zero with zero detections -> succeeds with 0 boxes.
        detector.mode = 'empty'
        assert client.post(f'/admin/attempts/{failed_att_id}/retry', headers=csrf).status_code == 200
        _wait_batch_done(client, b2)

        # Submit mixed review on r_mixed, check stale expected_review_id -> 409, then edit.
        res_mixed = client.get(f'/admin/reports/{r_mixed}/results').json()
        att_m = res_mixed['current_result']['attempt_id']
        d0, d1 = [d['id'] for d in res_mixed['current_result']['detections']]
        rev1 = client.post(
            f'/admin/reports/{r_mixed}/reviews', headers=csrf,
            json={
                'attempt_id': att_m,
                'disposition': 'confirmed',
                'note': 'Deteksi 0 benar, deteksi 1 salah.',
                'detection_judgments': {d0: 'confirmed', d1: 'false_positive'},
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert rev1.status_code == 201, rev1.text
        rev1_id = rev1.json()['review_id']

        submitted_tokens = []
        real_submit_review = BatchStore.submit_review

        def recording_submit_review(self, *args, **kwargs):
            submitted_tokens.append(kwargs['expected_review_id'])
            return real_submit_review(self, *args, **kwargs)

        monkeypatch.setattr(BatchStore, 'submit_review', recording_submit_review)
        padded_token = f' \t{rev1_id} \n'
        padded = client.post(
            f'/admin/reports/{r_mixed}/reviews', headers=csrf,
            json={
                'attempt_id': att_m,
                'disposition': 'needs_further_inspection',
                'expected_review_id': padded_token,
            },
        )
        assert submitted_tokens == [padded_token]
        assert padded.status_code == 409, padded.text

        stale = client.post(
            f'/admin/reports/{r_mixed}/reviews', headers=csrf,
            json={
                'attempt_id': att_m,
                'disposition': 'needs_further_inspection',
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert stale.status_code == 409

        rev2 = client.post(
            f'/admin/reports/{r_mixed}/reviews', headers=csrf,
            json={
                'attempt_id': att_m,
                'disposition': 'needs_further_inspection',
                'note': 'Perlu verifikasi ulang lapangan.',
                'detection_judgments': {d0: 'confirmed', d1: 'false_positive'},
                'expected_review_id': rev1_id,
            },
        )
        assert rev2.status_code == 201

        # Zero-detection video reviewed as no_confirmed_finding.
        res_zero = client.get(f'/admin/reports/{r_zero}/results').json()
        att_z = res_zero['current_result']['attempt_id']
        assert client.post(
            f'/admin/reports/{r_zero}/reviews', headers=csrf,
            json={
                'attempt_id': att_z,
                'disposition': 'no_confirmed_finding',
                'note': 'Tidak terlihat lubang pada frame bukti.',
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        ).status_code == 201

    # Reopen brand-new FastAPI app against the same SQLite + storage to verify persistence across restart.
    with TestClient(_make_app(tmp_path, detector)) as client2:
        _login(client2)
        counters = client2.get('/admin/counters').json()
        assert counters['reports'] == {'total': 3, 'pending': 0, 'selected': 2, 'rejected': 1}
        assert counters['processing']['succeeded_reports'] == 2
        assert counters['processing']['failed_reports'] == 0
        assert counters['attempts']['total'] == 3
        assert counters['attempts']['failed'] == 1
        assert counters['attempts']['succeeded'] == 2
        assert counters['review'] == {
            'eligible_reports': 2,
            'not_reviewed': 0,
            'confirmed': 0,
            'no_confirmed_finding': 1,
            'needs_further_inspection': 1,
            'total_review_records': 3,
        }
        assert counters['detections']['current_attempt_box_total'] == 2
        assert counters['detections']['confirmed_box_total'] == 1
        assert counters['detections']['false_positive_box_total'] == 1
        assert counters['detections']['zero_detection_succeeded_reports'] == 1

        batches = client2.get('/admin/batches').json()
        assert batches['active_batch_id'] is None
        assert len(batches['batches']) == 2
        detail = client2.get(f'/admin/reports/{r_mixed}/results').json()
        assert [r['disposition'] for r in detail['review_history']] == ['confirmed', 'needs_further_inspection']
        assert detail['current_review']['note'] == 'Perlu verifikasi ulang lapangan.'


def test_p07_review_concurrency_tokens_and_no_confirmed_finding_validation(tmp_path, h264_clip):
    clip = h264_clip.read_bytes()
    detector = _RouteFixtureDetector()

    with TestClient(_make_app(tmp_path, detector)) as client:
        csrf = _login(client)
        r1 = _upload(client, clip, 'Jalan Validasi')
        assert client.post(f'/admin/reports/{r1}/select', headers=csrf).status_code == 200
        b1 = client.post('/admin/batches/start', headers=csrf).json()['batch_id']
        _wait_batch_done(client, b1)

        res0 = client.get(f'/admin/reports/{r1}/results').json()
        assert res0['current_review'] is None
        assert res0['expected_review_id'] == NO_REVIEW_TOKEN
        att1 = res0['current_result']['attempt_id']
        d0, d1 = [d['id'] for d in res0['current_result']['detections']]

        # Omitted, null, empty, and whitespace-only expected_review_id rejected with 422.
        for bad_payload in (
            {'attempt_id': att1, 'disposition': 'confirmed'},
            {'attempt_id': att1, 'disposition': 'confirmed', 'expected_review_id': None},
            {'attempt_id': att1, 'disposition': 'confirmed', 'expected_review_id': ''},
            {'attempt_id': att1, 'disposition': 'confirmed', 'expected_review_id': '   '},
        ):
            assert client.post(f'/admin/reports/{r1}/reviews', headers=csrf, json=bad_payload).status_code == 422

        # no_confirmed_finding + confirmed judgment rejected with 422 without inserting history.
        bad_combo = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'no_confirmed_finding',
                'detection_judgments': {d0: 'confirmed', d1: 'false_positive'},
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert bad_combo.status_code == 422
        assert client.get(f'/admin/reports/{r1}/results').json()['review_history'] == []

        # no_confirmed_finding + false_positive accepted (201).
        rev1 = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'no_confirmed_finding',
                'detection_judgments': {d0: 'false_positive'},
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert rev1.status_code == 201
        rev1_id = rev1.json()['review_id']

        # Stale submission 1: reusing NO_REVIEW_TOKEN after rev1 -> 409, history unchanged.
        stale1 = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'confirmed',
                'expected_review_id': NO_REVIEW_TOKEN,
            },
        )
        assert stale1.status_code == 409
        after_s1 = client.get(f'/admin/reports/{r1}/results').json()
        assert len(after_s1['review_history']) == 1
        assert after_s1['current_review']['review_id'] == rev1_id

        # Valid revision with rev1_id -> 201 (no_confirmed_finding with omitted judgments also allowed).
        rev2 = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'no_confirmed_finding',
                'expected_review_id': rev1_id,
            },
        )
        assert rev2.status_code == 201
        rev2_id = rev2.json()['review_id']

        # Stale submission 2: reusing rev1_id after rev2 -> 409, history unchanged.
        stale2 = client.post(
            f'/admin/reports/{r1}/reviews', headers=csrf,
            json={
                'attempt_id': att1,
                'disposition': 'confirmed',
                'expected_review_id': rev1_id,
            },
        )
        assert stale2.status_code == 409
        after_s2 = client.get(f'/admin/reports/{r1}/results').json()
        assert len(after_s2['review_history']) == 2
        assert after_s2['current_review']['review_id'] == rev2_id
        assert after_s2['expected_review_id'] == rev2_id
