import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.dependencies import get_admin_identity, get_runtime
from app.main import app


@pytest.fixture
def client(sqlite_sessions):
    saved = app.dependency_overrides.copy()
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sqlite_sessions)
    app.dependency_overrides[get_admin_identity] = lambda: object()
    app.dependency_overrides[get_settings] = lambda: Settings(
        session_secret='test-encryption', jd_callback_key='test-receiver-key-32-characters-long')
    try:
        with TestClient(app) as http:
            yield http
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


def item(**changes):
    return dict(appkey='app-A', venderId='3600000', appsecert='demo-secret', invokeId='123',
                time='1762175305995', expires_in='31104000', token='sample-token-original') | changes


def push(client, *items):
    return client.post('/callbacks/jd/token/test-receiver-key-32-characters-long', data={'token': json.dumps({'token': [json.dumps(i) for i in items]})})


def test_push_then_read_masked_authorization(client):
    response = push(client, item())
    assert response.status_code == 200
    assert response.json() == {'code': '0', 'msg': 'success', 'data': ''}
    response = client.get('/admin/api/jd/authorizations')
    row, = response.json()['data']
    assert row['appkey'] == 'app-A' and row['vender_id'] == '3600000'
    assert row['expires_ms'] == 1793279305995
    assert 'sample-token-original' not in response.text and 'demo-secret' not in response.text


def test_newer_wins_and_history_counts_every_delivery(client):
    for changes in ({}, {}, {'token': 'conflict'}, {'time': '1'}, {'time': '1762175305996', 'token': 'newer'}):
        assert push(client, item(**changes)).status_code == 200
    assert push(client, item(appkey='app-B'), item(venderId='22')).status_code == 200
    rows = client.get('/admin/api/jd/authorizations').json()['data']
    assert len(rows) == 3
    original = next(row for row in rows if (row['appkey'], row['vender_id']) == ('app-A', '3600000'))
    history = client.get('/admin/api/jd/history', params={'scope': original['scope']}).json()
    assert [r['result'] for r in history['data']] == ['updated', 'stale', 'conflict', 'duplicate', 'created']
    assert len({r['request_id'] for r in history['data']}) == 5
    assert original['created_ms'] == 1762175305996


def test_invalid_batch_preserves_current_and_records_safe_failure(client):
    assert push(client, item()).status_code == 200
    invalid = item()
    del invalid['expires_in']
    response = push(client, item(time='1762175305997'), invalid)
    assert response.status_code == 400
    rows = client.get('/admin/api/jd/authorizations').json()['data']
    assert rows[0]['created_ms'] == 1762175305995
    history = client.get('/admin/api/jd/history')
    failure, original = history.json()['data']
    assert failure['result'] == 'failed' and failure['position'] == 2
    assert response.headers['X-Request-ID'] == failure['request_id']
    assert failure['created_ms'] == 1762175305995
    assert 'expires_in' in failure['reason']
    assert 'sample-token-original' not in history.text and 'demo-secret' not in history.text


def test_all_invalid_items_are_visible(client):
    first, second = item(), item()
    del first['appkey']
    del second['time']
    assert push(client, first, second).status_code == 400
    rows = sorted(client.get('/admin/api/jd/history').json()['data'], key=lambda r: r['position'])
    assert [r['position'] for r in rows] == [1, 2]
    assert rows[0]['vender_id'] == '3600000' and rows[0]['created_ms'] == 1762175305995
    assert rows[1]['appkey'] == 'app-A' and rows[1]['request_id'] == rows[0]['request_id']


def test_raw_json_address_and_admin_boundaries(client):
    assert client.post('/callbacks/jd/token/unknown', json=item()).status_code == 404
    assert client.post('/callbacks/jd/token/test-receiver-key-32-characters-long', json=item()).status_code == 200
    del app.dependency_overrides[get_admin_identity]
    for path in ('authorizations', 'history'):
        assert client.get('/admin/api/jd/' + path).status_code == 401


@pytest.mark.parametrize(('fields', 'expected'), [
    ({}, 'appkey 缺失'),
    ({'appKey': 42}, 'appKey(number)，要求 string'),
    ({'appKey': 'private-value', 'appkey': 'different'}, 'appKey 与 appkey 同时存在且值不一致'),
    ({'APP_KEY': 123}, 'APP_KEY(number)'),
    ({'appId': False}, 'appId(boolean)'),
    ({'appkey': None}, 'appkey(null)，要求 string'),
    ({'appkey': {'nested': 'private-value'}}, 'appkey(object)，要求 string'),
    ({'appkey': []}, 'appkey(array)，要求 string'),
    ({'appkey': ''}, 'appkey(string)，空字符串'),
    ({'appkey': '  '}, 'appkey(string)，全为空白'),
    ({'appkey': 'private-value '}, 'appkey(string)，首尾含空白'),
    ({'appkey': 'a' * 192}, 'appkey(string)，长度 192 超过 191'),
    ({'appkey': 'private:value'}, 'appkey(string)，含不允许的字符'),
])
def test_appkey_failure_diagnostics(client, caplog, fields, expected):
    row = item()
    del row['appkey']
    row.update(fields)
    row['private-field-name'] = 'private-value'
    response = push(client, row)
    assert response.status_code == 400
    assert response.json()['msg'] == '缺失或格式无效的字段：appkey'
    failure, = client.get('/admin/api/jd/history').json()['data']
    assert expected in failure['reason']
    assert failure['request_id'] == response.headers['X-Request-ID']
    assert failure['request_id'] in caplog.text and expected in caplog.text
    assert len(failure['reason']) <= 160
    for secret in ['private-value', 'private-field-name', 'sample-token-original', 'demo-secret']:
        assert secret not in caplog.text + failure['reason'] + response.text
    assert client.get('/admin/api/jd/authorizations').json()['data'] == []


@pytest.mark.parametrize(('content_type', 'body', 'status'), [
    ('application/json', json.dumps([item(), item(venderId='22')], indent=2).encode(), 200),
    ('application/x-www-form-urlencoded', b'token=%7b%22appKey%22%3a%22A%2bB%22%7d', 400),
    ('application/json', b'\xff invalid JSON', 400),
])
def test_raw_body_roundtrips_per_request(client, sqlite_sessions, content_type, body, status):
    from app.persistence.models import JdPushBody
    from sqlalchemy import select

    url = '/callbacks/jd/token/test-receiver-key-32-characters-long'
    response = client.post(url, headers={'content-type': content_type}, content=body)
    assert response.status_code == status
    with sqlite_sessions() as db:
        saved, = db.scalars(select(JdPushBody)).all()
        assert saved.raw_body == body
        assert saved.request_id == response.headers['X-Request-ID']
    rows = client.get('/admin/api/jd/history').json()['data']
    assert rows and all(r['request_id'] == saved.request_id and 'raw_body' not in r for r in rows)


def test_raw_body_excludes_wrong_address_and_incomplete_oversize_request(client, sqlite_sessions):
    from app.jd_tokens import MAX_BODY
    from app.persistence.models import JdPushBody
    from sqlalchemy import select

    assert client.post('/callbacks/jd/token/unknown', json=item()).status_code == 404
    response = client.post('/callbacks/jd/token/test-receiver-key-32-characters-long', content=b'x' * (MAX_BODY + 1))
    assert response.status_code == 400
    with sqlite_sessions() as db:
        assert db.scalar(select(JdPushBody)) is None


def test_jd_app_key_spelling_updates_same_authorization(client):
    camel = item()
    camel['appKey'] = camel.pop('appkey')
    assert push(client, camel).json() == {'code': '0', 'msg': 'success', 'data': ''}
    assert push(client, item(time='1762175305996', token='updated')).status_code == 200
    assert push(client, item(appKey='app-A', time='1762175305996', token='updated')).status_code == 200
    row, = client.get('/admin/api/jd/authorizations').json()['data']
    assert row['appkey'] == 'app-A' and row['created_ms'] == 1762175305996
    history = client.get('/admin/api/jd/history').json()['data']
    assert [r['result'] for r in history] == ['duplicate', 'updated', 'created']


def test_reveal_current_token_is_scoped_and_requires_admin(client):
    push(client, item())
    push(client, item(time='1762175305996', token='updated-test-token'))
    row, = client.get('/admin/api/jd/authorizations').json()['data']
    path = '/admin/api/jd/authorizations/' + row['scope'] + '/token'
    response = client.get(path)
    assert response.json()['data'] == {'token': 'updated-test-token'}
    assert response.headers['cache-control'] == 'no-store'
    assert client.get(path.replace(row['scope'], '0' * 64)).status_code == 404
    del app.dependency_overrides[get_admin_identity]
    assert client.get(path).status_code == 401


def test_history_uses_each_pushed_expiry(client):
    push(client, item(time='100', expires_in='60'), item(time='101', expires_in='120'))
    client.post('/callbacks/jd/token/test-receiver-key-32-characters-long', json=item(time='123', expires_in='3', appkey=None))
    push(client, item(time='200', expires_in=''))
    rows = client.get('/admin/api/jd/history').json()['data']
    assert [r['expires_ms'] for r in rows] == [None, 3123, 120101, 60100]
