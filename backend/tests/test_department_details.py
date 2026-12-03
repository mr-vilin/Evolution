from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.dependencies import get_admin_identity, get_runtime
from app.directory.details import department_details
from app.feishu.client import FeishuClient
from app.main import app
from app.persistence.models import DatasetState, Department, Employee
from app.persistence.read_service import SqlReadService


@pytest.fixture
def directory(sqlite_sessions):
    with sqlite_sessions.begin() as db:
        db.add(Department(id='0', feishu_department_id='0', name='组织', is_root=True))
        db.flush()
        db.add(Department(id='d', feishu_department_id='od_real', name='测试部门', parent_id='0', leader_user_id='main'))
        db.add(Employee(id='internal', feishu_user_id='main', name='主负责人', avatar_url='https://example.test/main.png'))
    return sqlite_sessions, SqlReadService(sqlite_sessions, 'secret')


@pytest.mark.parametrize('chat_id,status', [(None, 'pending_sync'), ('', 'not_set'), ('oc_real', 'bound')])
def test_local_details_distinguish_legacy_unbound_and_bound(directory, chat_id, status):
    sessions, reads = directory
    with sessions.begin() as db:
        row = db.get(Department, 'd')
        row.chat_id = chat_id
        if chat_id is not None:
            row.leaders = [{'user_id': 'main', 'leader_type': 1}, {'user_id': 'vice', 'leader_type': 2}]
    result, meta = department_details(SimpleNamespace(reads=reads, sessions=sessions), 'd')
    assert meta['data_version'] == 1
    assert result['chat_status'] == status and result['chat_id'] == (chat_id or None)
    assert result['leaders_collected'] == (chat_id is not None)
    assert result['leaders'][0]['name'] == '主负责人'
    if chat_id is not None:
        assert result['leaders'][1] == {'user_id': 'vice', 'name': 'vice', 'avatar_url': None, 'leader_type': 2}
    assert 'chat_name' not in result and 'chat_owner' not in result


def test_chat_request_uses_matching_user_id_namespace_and_escapes_path():
    def respond(request):
        assert request.method == 'GET'
        assert request.url.params['user_id_type'] == 'user_id'
        assert request.url.raw_path.startswith(b'/open-apis/im/v1/chats/oc%2Ftest?')
        return httpx.Response(200, json={'code': 0, 'data': {'name': '沟通群', 'owner_id': 'main'}})
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        api = FeishuClient('app', 'secret', http)
        api._token = lambda _: 'token'
        assert api.chat('oc/test')['owner_id'] == 'main'


def test_chat_permission_denial_is_explicit_and_does_not_echo_response():
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(400,
            json={'code': 99991672, 'msg': 'private response'}))) as http:
        api = FeishuClient('app', 'secret', http)
        api._token = lambda _: 'token'
        with pytest.raises(RuntimeError, match='^FEISHU_PERMISSION_REQUIRED$'):
            api.chat('oc')


def test_details_http_requires_admin_and_preserves_404(directory):
    sessions, reads = directory
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sessions, reads=reads)
    app.dependency_overrides[get_settings] = lambda: Settings()
    try:
        client = TestClient(app)
        assert client.get('/admin/api/departments/d/details').status_code == 401
        app.dependency_overrides[get_admin_identity] = lambda: SimpleNamespace(open_id='admin')
        assert client.get('/admin/api/departments/missing/details').status_code == 404
        assert client.get('/admin/api/departments/d/chat', params={'chat_id': 'arbitrary'}).status_code == 409
        response = client.get('/admin/api/departments/d/details')
        assert response.status_code == 200
        assert response.json()['data']['feishu_department_id'] == 'od_real'
    finally:
        app.dependency_overrides.clear()


def test_chat_http_rechecks_current_name_and_owner_after_permission_failure(directory, monkeypatch):
    sessions, reads = directory
    with sessions.begin() as db:
        db.get(Department, 'd').chat_id = 'oc'
    results = iter([None, ('群一', 'first'), ('群二', 'second')])
    calls = []

    def respond(self, request):
        path = request.url.path
        calls.append(path)
        if path.endswith('/tenant_access_token/internal'):
            payload = {'tenant_access_token': 'synthetic', 'expire': 3600}
        elif path.endswith('/chats/oc'):
            chat = next(results)
            if chat is None:
                return httpx.Response(400, json={'code': 99991672})
            payload = {'data': {'name': chat[0], 'owner_id': chat[1]}}
        else:
            user_id = path.rsplit('/', 1)[-1]
            payload = {'data': {'user': {'user_id': user_id, 'name': user_id}}}
        return httpx.Response(200, json={'code': 0, **payload})

    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', respond)
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sessions, reads=reads)
    app.dependency_overrides[get_settings] = lambda: Settings(feishu_app_id='app', feishu_app_secret='sample', feishu_tenant_key='test')
    app.dependency_overrides[get_admin_identity] = lambda: SimpleNamespace(open_id='admin')
    try:
        with TestClient(app) as client:
            assert client.get('/admin/api/departments/d/details').json()['data']['chat_id'] == 'oc'
            assert calls == []
            url = '/admin/api/departments/d/chat?chat_id=oc'
            assert client.get(url).status_code == 502
            for name, owner in [('群一', 'first'), ('群二', 'second')]:
                data = client.get(url).json()['data']
                assert (data['chat_name'], data['chat_owner']['user_id']) == (name, owner)
            assert sum(path.endswith('/tenant_access_token/internal') for path in calls) == 1
    finally:
        app.dependency_overrides.clear()
