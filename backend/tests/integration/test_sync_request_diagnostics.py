"""独立 MySQL 验证诊断可跨 worker / 会话查询，外层测试事务结束后回滚。"""
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx

from app.admin.router import change_logs
from app.feishu.client import FeishuClient
from app.feishu.sync_diagnostics import sync_diagnostics
from app.sync.worker import Worker


def test_mysql_request_history_survives_worker_replacement(mysql_sessions):
    job_id = uuid4().hex
    responses = iter([
        httpx.Response(429, json={'code': 99991400, 'msg': 'private-message'},
                       headers={'Retry-After': '0', 'X-Request-Id': 'req-rate'}),
        httpx.Response(200, json={'code': 0, 'data': {'user': {'user_id': 'private-user'}}}),
    ])
    worker = Worker(mysql_sessions, None)
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(responses))) as http:
        api = FeishuClient('app', 'private-secret', http)
        api.tokens['tenant'] = ('private-token', float('inf'))
        with sync_diagnostics(job_id, 5, check_lease=lambda: None, persist=worker._save_diagnostic):
            api.detail('user', 'private-user')

    runtime = SimpleNamespace(sessions=mysql_sessions)
    page = change_logs(job_id=job_id, object_type='feishu_request', limit=1, runtime=runtime)
    recovered, = page['data']
    prior = change_logs(job_id=job_id, object_type='feishu_request', limit=1, runtime=runtime,
                        cursor=int(page['meta']['next_cursor']))
    retry, = prior['data']
    assert retry['object_id'] == recovered['object_id']
    assert retry['after']['attempt'] == 5 and retry['after']['request_attempt'] == 1
    assert retry['after']['reason'] == '接口限流'
    assert retry['after']['request_id'] == 'req-rate' and retry['after']['http_status'] == 429
    assert recovered['after']['request_attempt'] == 2 and recovered['after']['outcome'] == 'recovered'
    assert 'private-' not in json.dumps([retry, recovered], default=str)
