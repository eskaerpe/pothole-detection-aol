from fastapi.testclient import TestClient

from app.contracts import NO_REVIEW_TOKEN
from test_p07_http_api_and_auth import (
    _RouteFixtureDetector, _login, _make_app, _upload, _wait_batch_done, h264_clip,  # noqa: F401
)


def _review_all(client, csrf, report_id, disposition='confirmed'):
    res = client.get(f'/admin/reports/{report_id}/results').json()
    current = res['current_result']
    judgments = {d['id']: 'confirmed' for d in current['detections']}
    body = {'attempt_id': current['attempt_id'], 'disposition': disposition,
            'expected_review_id': (res['current_review'] or {}).get('review_id', NO_REVIEW_TOKEN)}
    if disposition == 'confirmed':
        body['detection_judgments'] = judgments
    resp = client.post(f'/admin/reports/{report_id}/reviews', headers=csrf, json=body)
    assert resp.status_code == 201, resp.text


def test_priority_requires_login_and_csrf(tmp_path, h264_clip):
    with TestClient(_make_app(tmp_path, _RouteFixtureDetector())) as client:
        for path in ('/admin/priority', '/admin/priority/segments/x', '/admin/verification'):
            assert client.get(path).status_code == 401
        for path in ('/admin/verification/run-now', '/admin/verification/close-now'):
            assert client.post(path).status_code == 401
        assert client.post('/admin/verification/tasks/x', json={'response': 'sudah_ditangani'}).status_code == 401
        csrf = _login(client)
        assert client.post('/admin/verification/run-now').status_code == 403      # tanpa token CSRF
        assert client.post('/admin/verification/settings', json={'interval_months': 6}).status_code == 403
        assert client.get('/admin/priority?sort=foo', headers=csrf).status_code == 422
        assert client.get('/admin/priority?dir=sideways').status_code == 422
        assert client.get('/admin/priority/segments/missing').status_code == 404
        assert client.post('/admin/verification/settings', headers=csrf, json={'interval_months': 5}).status_code == 422
        assert client.post('/admin/verification/settings', headers=csrf, json={'interval_months': 12}).json()['interval_months'] == 12
        assert client.post('/admin/verification/close-now', headers=csrf).status_code == 409
        assert client.post('/admin/verification/run-now', headers=csrf).status_code == 409   # belum ada lubang
        assert client.post('/admin/verification/tasks/missing', headers=csrf,
                           json={'response': 'sudah_ditangani'}).status_code == 404
        assert client.post('/admin/verification/tasks/missing', headers=csrf,
                           json={'response': 'ditangani'}).status_code == 422
        assert client.get('/admin/priority').json()['segments'] == []


def test_pages_render_for_anonymous_and_logged_in_users(tmp_path):
    with TestClient(_make_app(tmp_path, _RouteFixtureDetector())) as client:
        for path, marker in (('/dashboard', 'Prioritas perbaikan jalan'), ('/verifikasi', 'Verifikasi berkala')):
            anon = client.get(path)
            assert anon.status_code == 200 and marker in anon.text and 'gov-login-form' in anon.text
            assert 'private' in anon.headers['cache-control']
        _login(client)
        for path in ('/dashboard', '/verifikasi'):
            page = client.get(path)
            assert page.status_code == 200 and 'id="pemerintah"' in page.text and 'gov-login-form' not in page.text
        assert '/static/pemerintah.js' in page.text
        assert client.get('/static/pemerintah.js').status_code == 200
        assert client.get('/static/pemerintah.css').status_code == 200
        admin = client.get('/admin').text
        assert 'href="/dashboard"' in admin and 'href="/verifikasi"' in admin


def test_end_to_end_review_to_dashboard_to_verification(tmp_path, h264_clip):
    clip = h264_clip.read_bytes()
    with TestClient(_make_app(tmp_path, _RouteFixtureDetector())) as client:
        csrf = _login(client)
        r1 = _upload(client, clip, 'Jl. Merdeka, Bandung')
        r2 = _upload(client, clip, 'jalan merdeka')
        r3 = _upload(client, clip, 'Jalan Kosong')
        for r in (r1, r2, r3):
            assert client.post(f'/admin/reports/{r}/select', headers=csrf).status_code == 200
        batch = client.post('/admin/batches/start', headers=csrf).json()['batch_id']
        _wait_batch_done(client, batch)
        # sebelum tinjauan: tidak ada yang dihitung
        assert client.get('/admin/priority').json()['segments'] == []
        _review_all(client, csrf, r1)
        _review_all(client, csrf, r2)
        _review_all(client, csrf, r3, 'no_confirmed_finding')

        overview = client.get('/admin/priority').json()
        assert [s['name'] for s in overview['segments']] == ['Jl. Merdeka, Bandung']
        seg = overview['segments'][0]
        assert seg['potholes']['aktif'] == 4 and seg['reports']['counted'] == 2     # 2 lubang per laporan
        assert seg['rank'] == 1 and seg['active'] and seg['score'] > 0
        assert overview['formula']['weights'] == {'P': 0.45, 'R': 0.35, 'U': 0.2}

        detail = client.get(f"/admin/priority/segments/{seg['id']}").json()
        assert len(detail['potholes']) == 4 and len(detail['reports']) == 2
        first = detail['potholes'][0]
        assert first['box']['x2'] > first['box']['x1'] and first['evidence_url']
        assert client.get(first['evidence_url']).status_code == 200                  # frame bukti bisa dibuka

        # mulai siklus manual -> semua lubang aktif punya tugas
        cycle = client.post('/admin/verification/run-now', headers=csrf)
        assert cycle.status_code == 201 and cycle.json()['progress']['total'] == 4
        view = client.get('/admin/verification').json()
        tasks = view['groups'][0]['tasks']
        assert view['cycle']['trigger'] == 'manual' and len(tasks) == 4 and tasks[0]['evidence_url']
        for task in tasks[:2]:
            ans = client.post(f"/admin/verification/tasks/{task['task_id']}", headers=csrf,
                              json={'response': 'sudah_ditangani', 'note': 'sudah ditambal'})
            assert ans.status_code == 200 and ans.json()['status'] == 'sudah_ditangani'
        client.post(f"/admin/verification/tasks/{tasks[2]['task_id']}", headers=csrf,
                    json={'response': 'sedang_dikerjakan'})
        mid = client.get('/admin/priority').json()['segments'][0]
        assert mid['potholes']['aktif'] == 2 and mid['potholes']['sudah_ditangani'] == 2
        assert mid['score'] < seg['score']                                           # jawaban memengaruhi skor
        assert client.get('/admin/verification').json()['cycle']['progress'] == {'dijawab': 3, 'total': 4}

        closed = client.post('/admin/verification/close-now', headers=csrf)
        assert closed.status_code == 200 and closed.json()['state'] == 'closed'
        final = client.get('/admin/priority').json()['segments'][0]
        assert final['unconfirmed_last_cycle'] == 1 and final['potholes']['belum_ditangani'] == 1
        late = client.post(f"/admin/verification/tasks/{tasks[3]['task_id']}", headers=csrf,
                           json={'response': 'sudah_ditangani'})
        assert late.status_code == 409
        assert client.get('/admin/verification').json()['cycle'] is None
        assert len(client.get('/admin/verification').json()['history']) == 1


def test_dashboard_survives_restart_and_start_sync(tmp_path, h264_clip):
    clip = h264_clip.read_bytes()
    with TestClient(_make_app(tmp_path, _RouteFixtureDetector())) as client:
        csrf = _login(client)
        r1 = _upload(client, clip, 'Jalan Restart')
        client.post(f'/admin/reports/{r1}/select', headers=csrf)
        _wait_batch_done(client, client.post('/admin/batches/start', headers=csrf).json()['batch_id'])
        _review_all(client, csrf, r1)
        assert client.get('/admin/priority').json()['summary']['potholes_active'] == 2
        client.post('/admin/verification/run-now', headers=csrf)
    with TestClient(_make_app(tmp_path, _RouteFixtureDetector())) as client:       # proses baru, DB sama
        _login(client)
        data = client.get('/admin/priority').json()
        assert data['summary']['potholes_active'] == 2 and data['cycle']['trigger'] == 'manual'
