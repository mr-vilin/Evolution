import json
import logging

import httpx
import pytest


@pytest.mark.parametrize('failure, expected, exception_type, status', [
    ('timeout', 'FEISHU_UNAVAILABLE', 'ReadTimeout', None),
    ('server', 'FEISHU_UNAVAILABLE', 'HTTPStatusError', 503),
    ('malformed', 'FEISHU_UNAVAILABLE', 'JSONDecodeError', 200),
    ('missing', 'FEISHU_DETAIL_MISSING', 'InvalidResponse', 200),
    ('platform', 'FEISHU_API_ERROR', 'FeishuAPIError', 200),
])
def test_sync_request_failure_is_correlated_and_redacted(caplog, failure, expected, exception_type, status):
    from app.feishu.client import FeishuClient
    from app.feishu.sync_diagnostics import sync_diagnostics, current_sync

    def respond(request):
        if request.url.path.endswith('/internal'):
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'private-token', 'expire': 7200},
                                  headers={'X-Request-Id': 'previous-request'})
        if failure == 'timeout':
            raise httpx.ReadTimeout('private-url')
        headers = {'X-Request-Id': 'private-data with spaces', 'X-Tt-Logid': 'log-safe'}
        if failure in ('malformed', 'server'):
            return httpx.Response(status, text='private-body', headers=headers)
        return httpx.Response(status, json={'code': 123 if failure == 'platform' else 0, 'msg': 'private-msg'},
                              headers=headers)

    caplog.set_level(logging.DEBUG)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        api = FeishuClient('app', 'private-secret', http)
        with pytest.raises(RuntimeError, match=f'^{expected}$'), sync_diagnostics('sync-job', 2):
            api.detail('user', 'private-id')
    assert current_sync.get() is None
    [line] = [line for line in caplog.messages if line.startswith('feishu.request_failed ')]
    event = json.loads(line.split(' ', 1)[1])
    assert (event['job_id'], event['attempt'], event['operation']) == ('sync-job', 2, 'user')
    assert (event['error_code'], event['exception_type'], event['http_status']) == (expected, exception_type, status)
    assert event['request_id'] is None and event['log_id'] == ('log-safe' if status else None)
    assert event['endpoint'] == 'contact/v3/users/{user_id}'
    assert 'private-' not in caplog.text and 'open.feishu.cn' not in caplog.text


def test_oidc_uses_app_token_then_nested_user_token():
    from app.feishu.client import FeishuClient
    def respond(request):
        if request.url.path.endswith('/app_access_token/internal'):
            return httpx.Response(200, json={"code": 0, "app_access_token": "app-token", "expire": 7200})
        if request.url.path.endswith('/oidc/access_token'):
            assert request.headers['authorization'] == 'Bearer app-token'
            return httpx.Response(200, json={"code": 0, "data": {"access_token": "user-token", "expires_in": 7200}})
        assert request.url.path.endswith('/user_info')
        assert request.headers['authorization'] == 'Bearer user-token'
        return httpx.Response(200, json={"code": 0, "data": {"open_id": "ou_a", "user_id": "u", "tenant_key": "tenant"}})
    api = FeishuClient('app', 'secret', httpx.Client(transport=httpx.MockTransport(respond)))
    assert api.login('code')['tenant_key'] == 'tenant'


def test_pagination_rejects_repeated_token_and_masks_upstream_errors():
    from app.feishu.client import FeishuClient
    def respond(request):
        if request.url.path.endswith('/tenant_access_token/internal'):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "sensitive", "expire": 7200})
        return httpx.Response(200, json={"code": 0, "data": {"has_more": True, "page_token": "same", "department_ids": []}})
    api = FeishuClient('a', 's', httpx.Client(transport=httpx.MockTransport(respond)))
    with pytest.raises(RuntimeError, match='INVALID_PAGINATION'):
        list(api.pages('scopes'))


def test_event_identity_and_missing_object_are_not_silently_accepted():
    from app.feishu.events import normalize_event
    payload = {"header": {"event_id": "e", "event_type": "contact.user.deleted_v3", "app_id": "a", "tenant_key": "t"}, "event": {"object": {}}}
    result = normalize_event(payload, 'a', 't')
    assert result['status'] == 'failed'
    assert result['payload']['error_code'] == 'EVENT_OBJECT_ID_MISSING'
    with pytest.raises(ValueError, match='EVENT_IDENTITY_MISMATCH'):
        normalize_event(payload, 'other', 't')


def test_scope_change_is_processable_without_object_id():
    from app.feishu.events import normalize_event
    result=normalize_event({'header':{'event_id':'scope','event_type':'contact.scope.updated_v3','app_id':'a','tenant_key':'t'},'event':{}},'a','t')
    assert result['status']=='queued'
