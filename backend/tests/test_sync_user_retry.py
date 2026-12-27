import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.admin.router import change_logs
from app.admin.sync_views import job_details
from app.feishu.client import FeishuClient
from app.feishu.sync_diagnostics import sync_diagnostics
from app.persistence.models import ChangeLog, Employee, EventInbox, PendingFact, SyncJob, SyncJobDetail, SystemSetting
from app.sync.collector import Collector
from app.sync.worker import Worker, utcnow


def user_response(identifier):
    return httpx.Response(200, json={'code': 0, 'data': {'user': {
        'user_id': identifier, 'name': '测试成员', 'department_ids': [],
        'status': {'is_resigned': False},
    }}}, headers={'X-Tt-Logid': 'recovered-log'})


def worker_for(sessions, http, identifiers):
    api = FeishuClient('app', 'private-secret', http)
    api.tokens['tenant'] = ('private-token', float('inf'))
    api.pages = lambda resource, **params: [{'user_ids': identifiers}] if resource == 'scopes' else []
    worker = Worker(sessions, Collector(api))
    assert worker.acquire(utcnow())
    job, _ = worker.jobs.submit('reconcile', None, 'schedule', utcnow())
    return worker, job.id


def test_retry_recovers_one_user_without_retrying_job(sqlite_sessions, monkeypatch, caplog):
    calls, delays = [], []
    monkeypatch.setattr('app.feishu.sync_diagnostics.time.sleep', delays.append)
    caplog.set_level(logging.DEBUG, logger='httpx')

    def respond(request):
        identifier = request.url.path.split('/')[-1]
        calls.append(identifier)
        if len(calls) == 1:
            raise httpx.ReadTimeout('private-url')
        if len(calls) == 2:
            return httpx.Response(200, json={'code': 99991400, 'msg': 'private-body'},
                                  headers={'Retry-After': '2', 'X-Ogw-Ratelimit-Reset': '4',
                                           'X-Request-Id': 'req-2', 'X-Tt-Logid': 'private-id with spaces'})
        return user_response(identifier)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        worker, job_id = worker_for(sqlite_sessions, http, ['private-a', 'private-b'])
        worker.step()
    assert calls == ['private-a'] * 3 + ['private-b']
    assert 1 <= delays[0] <= 1.25 and delays[1:] == [4]
    with sqlite_sessions() as db:
        job = db.get(SyncJob, job_id)
        assert (job.status, job.failure_count, job.retry_count, job.success_count) == ('succeeded', 0, 0, 3)
        assert not db.scalars(select(PendingFact)).all()
        assert len(job_details(db, job_id)) == 3
    # 另一次会话通过管理查询读取，不能依赖 worker 内存或已销毁容器的标准输出。
    data = change_logs(object_type='feishu_request', job_id=job_id, limit=20,
                       runtime=SimpleNamespace(sessions=sqlite_sessions))['data']
    assert len({row['object_id'] for row in data}) == 1
    recovered, limited, timeout = [row['after'] for row in data]
    assert [v['request_attempt'] for v in (timeout, limited, recovered)] == [1, 2, 3]
    assert timeout['exception_type'] == 'ReadTimeout' and timeout['http_status'] is None
    assert limited['request_id'] == 'req-2' and limited['log_id'] is None
    assert limited['retry_after_s'] == 4 and limited['feishu_code'] == 99991400
    assert recovered['outcome'] == 'recovered' and recovered['log_id'] == 'recovered-log'
    assert 'private-' not in json.dumps(data, default=str) + caplog.text


def test_exhaustion_preserves_employee_and_message_after_staging(sqlite_sessions, monkeypatch):
    monkeypatch.setattr('app.feishu.sync_diagnostics.time.sleep', lambda _: None)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(503, text='private-body', headers={'X-Request-Id': 'req-down'})

    with sqlite_sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='原姓名', mobile='12345', sync_quality='complete'))
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        worker, job_id = worker_for(sqlite_sessions, http, ['u'])
        original = worker.publisher.publish

        def publish_from_checkpoint(candidate, *args, **kwargs):
            with sqlite_sessions() as db:
                restored = worker._staged_candidate(db.get(SyncJob, job_id))
            return original(restored, *args, **kwargs)

        monkeypatch.setattr(worker.publisher, 'publish', publish_from_checkpoint)
        worker.step()
    assert len(calls) == 3
    with sqlite_sessions() as db:
        job = db.get(SyncJob, job_id)
        assert (job.failure_count, job.success_count, job.retry_count) == (1, 1, 0)
        employee = db.get(Employee, 'u')
        assert (employee.name, employee.mobile, employee.sync_quality) == ('原姓名', '12345', 'pending_verification')
        row = db.scalar(select(SyncJobDetail).where(SyncJobDetail.status == 'failed'))
        assert row.error_code == 'FEISHU_UNAVAILABLE'
        assert 'HTTP 503' in row.error_message and '3 次' in row.error_message
        assert '必填字段' not in row.error_message
        logs = db.scalars(select(ChangeLog).where(ChangeLog.object_type == 'feishu_request').order_by(ChangeLog.id)).all()
        assert len(logs) == 3 and logs[-1].after_data['outcome'] == 'failed'
        assert logs[-1].object_id in row.error_message


@pytest.mark.parametrize('status,code,headers,reason', [
    (400, 99991672, {}, '权限'),
    (403, 99991403, {}, '额度'),
    (429, 99991400, {'Retry-After': '90'}, '限流'),
    (200, 123, {}, '拒绝'),
    (200, 0, {}, '缺少详情'),
])
def test_permanent_or_over_budget_failure_does_not_sleep(sqlite_sessions, status, code, headers, reason):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={'code': code}, headers=headers)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        worker, job_id = worker_for(sqlite_sessions, http, ['u'])
        worker.step()
    with sqlite_sessions() as db:
        row = db.scalar(select(SyncJobDetail).where(SyncJobDetail.status == 'failed'))
        assert len(calls) == 1 and reason in row.error_message
        assert '1 次' in row.error_message


def test_expired_lease_prevents_resend(monkeypatch):
    calls = []
    monkeypatch.setattr('app.feishu.sync_diagnostics.time.sleep', lambda _: None)

    def respond(request):
        calls.append(request)
        raise httpx.ConnectError('private-error')

    def check():
        raise ValueError('STALE_LEASE')

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        api = FeishuClient('app', 'secret', http)
        api.tokens['tenant'] = ('private-token', float('inf'))
        with sync_diagnostics('job', 1, check_lease=check), pytest.raises(ValueError, match='STALE_LEASE'):
            api.detail('user', 'u')
    assert len(calls) == 1


def test_legacy_employee_failure_gets_accurate_hint_without_rewriting_history(sqlite_sessions):
    with sqlite_sessions.begin() as db:
        db.add(SyncJob(id='old', type='reconcile', status='succeeded', requested_by='schedule'))
        db.flush()
        db.add(SyncJobDetail(job_id='old', object_type='employee', object_id='u', status='failed',
                             error_code='FEISHU_UNAVAILABLE', error_message='必填字段或关系未通过校验'))
    with sqlite_sessions() as db:
        row, = job_details(db, 'old')
        assert '飞书员工详情' in row['error_message']
        assert 'HTTP' not in row['error_message'] and '必填字段' not in row['error_message']
        assert db.get(SyncJobDetail, row['id']).error_message == '必填字段或关系未通过校验'


def test_event_detail_retry_records_event_without_creating_job(sqlite_sessions):
    with sqlite_sessions.begin() as db:
        db.add(SystemSetting(setting_key='reconcile_schedule', value='{"enabled":false}'))
        db.add(EventInbox(event_id='evt', event_type='contact.user.updated_v3', object_id='u',
                          payload={}, status='queued', received_at=utcnow()))
    replies = iter([httpx.Response(502, headers={'Retry-After': '0'}), user_response('u')])
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(replies))) as http:
        api = FeishuClient('app', 'secret', http)
        api.tokens['tenant'] = ('token', float('inf'))
        worker = Worker(sqlite_sessions, Collector(api))
        assert worker.acquire(utcnow()) and worker.step()
    with sqlite_sessions() as db:
        assert db.get(EventInbox, 'evt').status == 'succeeded'
        assert db.scalar(select(SyncJob)) is None
        logs = db.scalars(select(ChangeLog).where(ChangeLog.object_type == 'feishu_request').order_by(ChangeLog.id)).all()
        assert [log.after_data['outcome'] for log in logs] == ['retry', 'recovered']
        assert all(log.job_id is None and log.event_id == 'evt' for log in logs)


def test_diagnostic_write_error_never_replays_business(sqlite_sessions, caplog, monkeypatch):
    def unavailable(_):
        raise RuntimeError('private-database-message')

    replies = iter([httpx.Response(503, headers={'Retry-After': '0'}), user_response('u')])
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(replies))) as http:
        worker, job_id = worker_for(sqlite_sessions, http, ['u'])
        monkeypatch.setattr(worker, '_save_diagnostic', unavailable)
        worker.step()
    with sqlite_sessions() as db:
        job = db.get(SyncJob, job_id)
        assert job.status == 'succeeded' and job.failure_count == job.retry_count == 0
    assert 'feishu.diagnostic_write_failed' in caplog.text
    assert 'private-' not in caplog.text


def test_invalid_user_never_reports_recovery(sqlite_sessions):
    replies = iter([httpx.Response(503, headers={'Retry-After': '0'}), user_response('wrong')])
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(replies))) as http:
        worker, job_id = worker_for(sqlite_sessions, http, ['u'])
        worker.step()
    with sqlite_sessions() as db:
        logs = db.scalars(select(ChangeLog).where(ChangeLog.object_type == 'feishu_request').order_by(ChangeLog.id)).all()
        assert [log.after_data['outcome'] for log in logs] == ['retry', 'failed']
        row = db.scalar(select(SyncJobDetail).where(SyncJobDetail.job_id == job_id, SyncJobDetail.status == 'failed'))
        assert row.error_code == 'FEISHU_ID_MISMATCH' and '标识不一致' in row.error_message
        assert not db.scalar(select(Employee))
