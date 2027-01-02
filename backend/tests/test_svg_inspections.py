import hashlib
import hmac
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.dependencies import get_admin_identity, get_runtime
from app.main import app

ADMIN = '/admin/api/svg-inspections'
UPLOAD = '/api/v1/svg-inspections'
WRITE = {'X-CSRF-Token': 'local-test'}
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 25"><circle cx="20" cy="10" r="8" fill="red"/></svg>'


@pytest.fixture
def api(sqlite_sessions, monkeypatch):
    admin = SimpleNamespace(open_id='tester', csrf_hash=hmac.new(b'test', b'local-test', hashlib.sha256).hexdigest())
    overrides = app.dependency_overrides
    monkeypatch.setitem(overrides, get_runtime, lambda: SimpleNamespace(sessions=sqlite_sessions))
    monkeypatch.setitem(overrides, get_admin_identity, lambda: admin)
    monkeypatch.setitem(overrides, get_settings, lambda: Settings(session_secret='test'))
    with TestClient(app) as client:
        yield client


def create_sender(api, name='物料系统'):
    response = api.post(ADMIN + '/senders', headers=WRITE, json={'name': name})
    assert response.status_code == 201, response.text
    return response.json()['data']


def test_sender_key_is_write_only_rotatable_and_revocable(api):
    assert api.post(ADMIN + '/senders', json={'name': '系统'}).status_code == 403
    sender = create_sender(api)
    assert sender['key'] not in api.get(ADMIN + '/senders').text
    url = f"{ADMIN}/senders/{sender['id']}"
    assert api.post(UPLOAD).status_code == 401
    auth = {'Authorization': 'Bearer ' + sender['key']}
    assert api.post(UPLOAD, headers=auth).status_code == 415
    new = api.post(url + '/rotate', headers=WRITE).json()['data']
    assert sender['id'] == new['id'] and sender['key'] != new['key']
    assert api.post(UPLOAD, headers=auth).status_code == 401
    api.post(url + '/revoke', headers=WRITE).raise_for_status()
    assert api.post(UPLOAD, headers={'Authorization': 'Bearer ' + new['key']}).status_code == 401


def test_versioned_prompt_is_admin_controlled(api):
    url = ADMIN + '/prompt'
    assert api.get(url).json()['data'] == {'version': 0, 'text': ''}
    assert api.put(url, headers=WRITE, json={'version': 0, 'text': ' '}).status_code == 422
    edit = {'version': 0, 'text': '只核对杯子数量'}
    assert api.put(url, headers=WRITE, json=edit).json()['data'] == {'version': 1, 'text': edit['text']}
    assert api.put(url, headers=WRITE, json={**edit, 'text': '并发变更'}).status_code == 409
    assert api.get(url).json()['data']['text'] == edit['text']


@pytest.fixture
def cloud(api, monkeypatch):
    import httpx

    settings = Settings(session_secret='test', svg_cos_bucket='svg-test-1234567890', svg_cos_region='ap-guangzhou',
                        svg_cos_prefix='evolution/test',
                        svg_cos_secret_id='example', svg_cos_secret_key='local-only', svg_ark_api_key='example-ark')
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    files, calls = {}, []

    def transport(self, request):
        if request.url.host == 'svg-test-1234567890.cos.ap-guangzhou.myqcloud.com':
            assert request.headers['authorization'].startswith('q-sign-algorithm=sha1&')
            if request.method == 'PUT':
                if request.headers.get('x-cos-forbid-overwrite') == 'true' and request.url.path in files:
                    return httpx.Response(409)
                files[request.url.path] = request.read()
                return httpx.Response(200)
            if request.method == 'GET':
                return httpx.Response(200, content=files[request.url.path])
        assert request.url.host == 'ark.cn-beijing.volces.com'
        calls.append(request)
        return httpx.Response(200, json={'choices': [{'message': {
            'content': '{"verdict":"fail","reason":"少了一杯","issues":["杯子数量不同"]}'}}]})

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', transport)
    return settings, files, calls


def submit(api, sender, svg=SVG, reference=None, token='ticket-1'):
    files = {'file': ('咖啡.svg', svg, 'image/svg+xml')}
    if reference:
        files['reference_image'] = ('对照.png', reference, 'image/png')
    return api.post(UPLOAD, headers={'Authorization': 'Bearer ' + sender['key'], 'Idempotency-Key': token},
                    files=files, data={'sent_at': '2026-12-30T23:59:59+08:00'})


@pytest.mark.parametrize('prefix,agent,legacy,other', [
    ('evolution/test', 'production', 'svg-inspections/test', 'evolution/prod'),
    ('evolution/prod', 'test', 'svg-inspections/production', 'evolution/test'),
])
def test_storage_scope_is_independent_of_agent(api, cloud, prefix, agent, legacy, other):
    from app.svg_inspections.storage import Storage, StorageError

    settings, files, _ = cloud
    settings.svg_cos_prefix = prefix
    settings.agent_environment = agent
    assert submit(api, create_sender(api)).status_code == 202
    key = next(iter(files)).lstrip('/')
    assert key.startswith(prefix + '/')
    storage = Storage(settings)
    assert storage.get(key) == SVG
    old = key.replace(prefix, legacy)
    files['/' + old] = SVG
    assert storage.get(old) == SVG
    assert storage.publish_preview(old.replace('original.svg', 'preview.png'), b'png') == b'png'
    with pytest.raises(StorageError):
        storage.put(old, SVG, 'image/svg+xml')
    for invalid in (key.replace(prefix, other), key.replace(prefix, prefix + '-copy'),
                    key.replace(prefix, 'svg-inspections/' + agent), key.replace(prefix, prefix + '/../prod')):
        with pytest.raises(StorageError):
            storage.get(invalid)
        with pytest.raises(StorageError):
            storage.put(invalid, SVG, 'image/svg+xml')
        with pytest.raises(StorageError):
            storage.publish_preview(invalid.replace('original.svg', 'preview.png'), b'png')


def test_missing_or_invalid_prefix_cannot_write(api, cloud, sqlite_sessions):
    from pydantic import ValidationError
    from sqlalchemy import select
    from app.persistence.models import SvgInspection

    with pytest.raises(ValidationError):
        Settings(svg_cos_prefix='evolution/test/../prod')
    cloud[0].svg_cos_prefix = ''
    res = submit(api, create_sender(api))
    assert res.status_code == 503 and res.json()['error']['code'] == 'COS_UNAVAILABLE'
    assert not cloud[1]
    with sqlite_sessions() as db:
        assert db.scalar(select(SvgInspection)) is None


def test_upload_keeps_original_and_deduplicates_per_sender(api, cloud):
    _, files, _ = cloud
    sender = create_sender(api)
    response = submit(api, sender)
    assert response.status_code == 202, response.text
    result = response.json()['data']
    assert response.headers['x-request-id'] == response.json()['meta']['request_id']
    assert result['status'] == 'accepted' and len(files) == 1 and SVG in files.values()
    assert submit(api, sender).json()['data'] == result
    assert submit(api, sender, SVG.replace(b'red', b'blue')).status_code == 409
    assert submit(api, create_sender(api, '第二系统')).json()['data'] != result
    assert len(files) == 2
    listing = api.get(ADMIN).json()
    assert listing['meta']['total'] == 2
    assert listing['data'][0]['status'] == 'waiting'
    assert listing['data'][0]['sent_at'] == '2026-12-30T15:59:59Z'
    assert api.get(ADMIN, params={'sender_id': sender['id'], 'keyword': '咖'}).json()['meta']['total'] == 1


@pytest.mark.parametrize('bad', [
    b'<!DOCTYPE svg><svg/>', b'<svg onload="alert()"/>', b'<svg><animate/></svg>',
    b'<svg><image href="file:///etc/passwd"/></svg>', b'<svg><foreignObject/></svg>',
    b'<svg><style>.a{fill:url(https://example.org)}</style></svg>', b'<svg><script/></svg>',
])
def test_active_upload_rejected_before_storage(api, cloud, bad):
    assert submit(api, create_sender(api), bad).status_code == 422
    assert not cloud[1]


def test_dual_images_backlog_and_original_prompt(api, cloud, sqlite_sessions):
    import base64
    import json
    from io import BytesIO
    from PIL import Image
    from app.svg_inspections.worker import process_one

    settings, files, calls = cloud
    buf = BytesIO()
    Image.new('RGB', (5, 4), 'green').save(buf, format='PNG')
    ref = buf.getvalue()
    sender = create_sender(api)
    assert submit(api, sender, reference=b'bad').status_code == 422
    assert submit(api, sender, SVG * 60000).status_code == 413
    result = submit(api, sender, reference=ref).json()['data']
    url = ADMIN + '/' + result['inspection_id']
    assert process_one(sqlite_sessions, settings)
    assert not process_one(sqlite_sessions, settings)
    assert not calls
    preview = api.get(url + '/files/preview')
    assert Image.open(BytesIO(preview.content)).size == (1600, 800)
    source = api.get(url + '/files/source')
    assert source.content == SVG and source.headers['content-type'].startswith('text/plain')
    assert source.headers['x-content-type-options'] == 'nosniff'
    assert api.get(url + '/files/reference').content == ref
    for version, text in enumerate(['第一版', '第二版']):
        api.put(ADMIN + '/prompt', headers=WRITE, json={'version': version, 'text': text}).raise_for_status()
    assert api.get(url).json()['data']['status'] == 'queued'
    assert process_one(sqlite_sessions, settings)
    item = api.get(url).json()['data']
    assert item['status'] == 'fail' and item['reason'] == '少了一杯'
    assert item['prompt_version'] == 1 and item['prompt'] == '第一版'
    assert item['issues'] == ['杯子数量不同']
    assert api.post(url + '/retry', headers=WRITE).status_code == 409
    payload = json.loads(calls[0].read())
    assert payload['model'] == 'kimi-k3-2-flash-261221'
    assert '第一版' in str(payload) and '第二版' not in str(payload)
    images = [p['image_url']['url'] for p in payload['messages'][-1]['content'] if p['type'] == 'image_url']
    assert [base64.b64decode(i.split(',')[1]) for i in images] == [preview.content, ref]
    assert len(files) == 3 and len(calls) == 1


def test_storage_failure_never_accepts_or_lists_a_partial_record(api, cloud, monkeypatch):
    from app.svg_inspections.storage import Storage, StorageError

    sender = create_sender(api)
    def offline(*args):
        raise StorageError('存储故障')
    with monkeypatch.context() as patch:
        patch.setattr(Storage, 'put', offline)
        assert submit(api, sender).status_code == 503
        assert api.get(ADMIN).json()['meta']['total'] == 0
    assert submit(api, sender).status_code == 202
    assert api.get(ADMIN).json()['meta']['total'] == 1


def test_retry_and_expiry_preserve_verdict(api, cloud, sqlite_sessions, monkeypatch):
    from datetime import timedelta
    from sqlalchemy import select
    from app.persistence.models import SvgInspection, SvgApiCall
    from app.svg_inspections import worker
    settings, files, calls = cloud
    sender = create_sender(api)
    api.put(ADMIN + '/prompt', headers=WRITE, json={'version': 0, 'text': '核对杯子'}).raise_for_status()
    url = ADMIN + '/' + submit(api, sender).json()['data']['inspection_id']
    def timeout(*args):
        raise worker.ModelError('模型超时')
    with monkeypatch.context() as patch:
        patch.setattr(worker, 'evaluate', timeout)
        for expected in ('queued', 'queued', 'error'):
            assert worker.process_one(sqlite_sessions, settings)
            assert not worker.process_one(sqlite_sessions, settings)
            assert api.get(url).json()['data']['status'] == expected
            with sqlite_sessions.begin() as db:
                db.scalar(select(SvgInspection)).due_at = None
    assert api.get(url + '/files/preview').status_code == 200
    assert api.post(url + '/retry').status_code == 403
    assert api.post(url + '/retry', headers=WRITE).status_code == 202
    assert worker.process_one(sqlite_sessions, settings)
    with sqlite_sessions.begin() as db:
        db.scalar(select(SvgInspection)).received_at -= timedelta(days=180)
        assert db.scalar(select(SvgApiCall).filter_by(status_code=403)).actor == 'admin:tester'
    assert api.get(url + '/files/preview').status_code == 410
    worker.expire_batch(sqlite_sessions)
    assert api.get(url).json()['data']['status'] == 'fail'
    with sqlite_sessions.begin() as db:
        db.scalar(select(SvgInspection)).received_at -= timedelta(days=185)
    worker.expire_batch(sqlite_sessions)
    assert api.get(url).status_code == 404


def test_ark_invalid_json_and_forbidden_do_not_produce_a_verdict(cloud, monkeypatch):
    import httpx
    from app.svg_inspections.ark import evaluate, ModelError

    for code, transient in [(403, False), (429, True), (200, True)]:
        monkeypatch.setattr(httpx.HTTPTransport, 'handle_request',
                            lambda *args: httpx.Response(code, json={'choices': []}))
        with pytest.raises(ModelError) as info:
            evaluate(cloud[0], 'test', 'prompt', b'png', None, None)
        assert info.value.transient == transient

def test_lost_lease_cannot_replace_the_published_image(api, cloud, sqlite_sessions, monkeypatch):
    from datetime import timedelta
    from sqlalchemy import select
    from app.persistence.models import SvgInspection
    from app.svg_inspections import worker

    settings, files, _ = cloud
    url = ADMIN + '/' + submit(api, create_sender(api)).json()['data']['inspection_id']
    def paused_render(data):
        with sqlite_sessions.begin() as db:
            db.scalar(select(SvgInspection)).due_at = worker.utcnow() - timedelta(seconds=1)
        monkeypatch.setattr(worker, 'render', lambda data: b'published')
        assert worker.process_one(sqlite_sessions, settings)
        return b'stale'
    monkeypatch.setattr(worker, 'render', paused_render)
    assert worker.process_one(sqlite_sessions, settings)
    assert api.get(url + '/files/preview').content == b'published'


def test_upload_api_declares_independent_credentials(api):
    spec = api.get('/openapi.json').json()
    assert spec['paths'][UPLOAD]['post']['security'] == [{'SvgUploadKey': []}]
    assert spec['components']['securitySchemes']['SvgUploadKey']['scheme'] == 'bearer'


def test_interrupted_file_response_is_not_a_completed_call(sqlite_sessions):
    import asyncio
    from sqlalchemy import select
    from app.persistence.models import SvgApiCall
    from app.svg_inspections.router import SvgAuditMiddleware

    async def downstream(scope, receive, send):
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'incomplete'})

    async def disconnected(message):
        if message['type'] == 'http.response.body':
            raise OSError('client disconnected')

    scope = {'type': 'http', 'path': ADMIN + '/abc/files/preview', 'method': 'GET',
             'state': {'svg_sessions': sqlite_sessions}, 'route': SimpleNamespace(name='download', path=ADMIN)}
    with pytest.raises(OSError):
        asyncio.run(SvgAuditMiddleware(downstream)(scope, None, disconnected))
    with sqlite_sessions() as db:
        call = db.scalars(select(SvgApiCall)).one()
        assert call.status_code is None and call.request_id == scope['state']['svg_request_id']


def test_backlogged_cleanup_keeps_fresh_receipts(sqlite_sessions):
    from datetime import timedelta
    from sqlalchemy import select
    from app.persistence.models import SvgApiCall
    from app.svg_inspections.worker import utcnow, expire_batch

    with sqlite_sessions.begin() as db:
        for number in range(202):
            start = utcnow() - timedelta(days=366 if number < 201 else 0)
            db.add(SvgApiCall(request_id=str(number), operation='list', method='GET', route=ADMIN,
                              started_at=start, finished_at=start, duration_ms=0))
    assert expire_batch(sqlite_sessions)
    assert not expire_batch(sqlite_sessions)
    with sqlite_sessions() as db:
        assert db.scalars(select(SvgApiCall.request_id)).all() == ['201']
