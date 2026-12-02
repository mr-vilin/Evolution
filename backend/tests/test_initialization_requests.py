import asyncio
import logging

import httpx
import pytest

from app.feishu.client import FeishuClient


def test_retry_reads_only_the_failed_page(caplog):
    caplog.set_level(logging.INFO)
    cursors = []
    lease_checks = []

    def respond(request):
        if request.url.path.endswith('/internal'):
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'private-token', 'expire': 2000})
        cursor = request.url.params.get('page_token')
        cursors.append(cursor)
        if len(cursors) == 2:
            raise httpx.ReadTimeout('sensitive URL or request body')
        return httpx.Response(200, json={'code': 0, 'data': {
            'items': [len(cursors)], 'has_more': cursor is None, 'page_token': 'private-cursor'}})

    client = FeishuClient('a', 'private-secret')
    with client.for_initialization('job-123', lambda: lease_checks.append(True),
                                   transport=httpx.MockTransport(respond)) as api:
        pages = list(api.pages('users', department_id='private-id'))

    assert [page['items'] for page in pages] == [[1], [3]]
    assert cursors == [None, 'private-cursor', 'private-cursor']
    assert lease_checks
    assert 'job-123' in caplog.text and 'ReadTimeout' in caplog.text
    assert 'private-' not in caplog.text and 'sensitive URL' not in caplog.text


@pytest.mark.parametrize('status, code, delay, attempts, error', [
    (429, 99991400, '0', 3, 'FEISHU_UNAVAILABLE'),
    (200, 99991400, '0', 3, 'FEISHU_UNAVAILABLE'),
    (429, 99991400, '90', 1, 'FEISHU_UNAVAILABLE'),
    (400, 99991672, None, 1, 'FEISHU_PERMISSION_REQUIRED'),
    (429, 99991403, None, 1, 'FEISHU_API_ERROR'),
    (400, 123, None, 1, 'FEISHU_API_ERROR'),
])
def test_initialization_token_obeys_retry_limits(status, code, delay, attempts, error):
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(status, json={'code': code},
                              headers={'X-Ogw-Ratelimit-Reset': delay} if delay else {})

    api = FeishuClient('app', 'secret')
    with api.for_initialization('job', lambda: None, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match=error) as failure:
            list(client.pages('scopes'))
    assert calls == ['/open-apis/auth/v3/tenant_access_token/internal'] * attempts
    if delay == '90':
        assert '90 秒' in failure.value.summary(0, 0)


def test_unusable_token_expiration_preserves_request_id_without_retry():
    def respond(request):
        return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'private', 'expire': None},
                              headers={'X-Request-Id': 'request-expire'})

    api = FeishuClient('app', 'secret')
    with api.for_initialization('job', lambda: None, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match='FEISHU_API_ERROR') as failure:
            list(client.pages('scopes'))
    assert failure.value.fields['attempt'] == 1
    assert failure.value.fields['request_id'] == 'request-expire'
    assert '有效期' in failure.value.summary(0, 0)


def test_wall_clock_budget_cancels_stalled_request(monkeypatch):
    from app.feishu import initialization_requests
    monkeypatch.setattr(initialization_requests, 'BUDGET_SECONDS', 0.05)
    cancelled = []

    async def respond(request):
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(True)

    api = FeishuClient('app', 'secret')
    with api.for_initialization('job', lambda: None, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match='FEISHU_UNAVAILABLE') as failure:
            list(client.pages('scopes'))
    assert cancelled == [True]
    assert failure.value.fields['exception_type'] == 'TimeoutError'
    assert failure.value.fields.get('http_status') is None


def test_stale_lease_stops_retry_and_ordinary_calls_are_single_attempt():
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path.endswith('/app_access_token/internal'):
            return httpx.Response(200, json={'code': 0, 'expire': 2000, 'app_access_token': 'test'})
        return httpx.Response(503, headers={'Retry-After': '0'})

    def lost_lease():
        raise ValueError('STALE_LEASE')

    transport = httpx.MockTransport(respond)
    with httpx.Client(transport=transport) as http:
        client = FeishuClient('a', 's', http)
        with client.for_initialization('job', lost_lease, transport=transport) as api:
            with pytest.raises(ValueError, match='STALE_LEASE'):
                list(api.pages('users'))
        with pytest.raises(RuntimeError, match='FEISHU_UNAVAILABLE'):
            client.login('single-use')
        with pytest.raises(RuntimeError, match='FEISHU_UNAVAILABLE'):
            list(client.pages('scopes'))
    assert calls == ['/open-apis/auth/v3/tenant_access_token/internal',
                     '/open-apis/auth/v3/app_access_token/internal',
                     '/open-apis/authen/v1/oidc/access_token',
                     '/open-apis/auth/v3/tenant_access_token/internal']
