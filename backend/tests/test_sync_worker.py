import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from test_sync_persistence import sessions
from app.persistence.models import WorkerLease, SyncJob, EventInbox, DatasetState, ChangeLog


def test_auto_retry_clears_error_but_preserves_failure_history(sessions, caplog):
    from app.feishu.client import FeishuClient
    from app.sync.collector import Collector
    from app.sync.worker import Worker, utcnow

    failures = 0

    def respond(request):
        nonlocal failures
        if request.url.path.endswith('/internal'):
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': 'private-token', 'expire': 7200})
        if request.url.path.endswith('/scopes') and not failures:
            failures += 1
            return httpx.Response(429, json={'code': 99991400, 'msg': 'private-body'},
                                  headers={'X-Request-Id': 'req-1', 'X-Tt-Logid': 'log-1', 'Retry-After': '5'})
        return httpx.Response(200, json={'code': 0, 'data': {'has_more': False, 'items': []}})

    caplog.set_level(logging.INFO)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        worker = Worker(sessions, Collector(FeishuClient('app', 'private-secret', http)))
        job, _ = worker.jobs.submit('reconcile', None, 'schedule', utcnow())
        assert worker.acquire(utcnow())
        assert worker.step()
        with sessions.begin() as db:
            row = db.get(SyncJob, job.id)
            assert (row.status, row.error_code) == ('queued', 'FEISHU_UNAVAILABLE')
            row.lease_expires_at = utcnow() - timedelta(seconds=1)
        assert worker.step()
    with sessions() as db:
        row = db.get(SyncJob, job.id)
        assert (row.status, row.execution_count, row.retry_count, row.failure_count) == ('succeeded', 2, 1, 0)
        assert (row.error_code, row.error_detail) == (None, None)
        failure = db.scalar(select(ChangeLog).where(ChangeLog.job_id == job.id, ChangeLog.object_type == 'sync_job'))
        assert failure.after_data['error_code'] == 'FEISHU_UNAVAILABLE'
    [event] = [json.loads(line.split(' ', 1)[1]) for line in caplog.messages if line.startswith('feishu.request_failed ')]
    assert (event['job_id'], event['attempt'], event['operation']) == (job.id, 1, 'scopes')
    assert (event['http_status'], event['feishu_code'], event['retry_after_s']) == (429, 99991400, 5)
    assert (event['request_id'], event['log_id']) == ('req-1', 'log-1')
    assert event['elapsed_ms'] >= 0 and 'private-' not in caplog.text


def test_legacy_success_hides_attempt_error_without_rewriting_history(sessions):
    from app.admin.router import sync_job_progress
    with sessions.begin() as db:
        db.add(SyncJob(id='legacy', type='reconcile', requested_by='schedule', status='succeeded',
                       attempt=2, retry_count=1, error_code='FEISHU_UNAVAILABLE', error_detail='old'))
    data = sync_job_progress('legacy', runtime=SimpleNamespace(sessions=sessions))['data']
    assert (data['error_code'], data['error_detail']) == (None, None)
    with sessions() as db:
        assert db.get(SyncJob, 'legacy').error_code == 'FEISHU_UNAVAILABLE'


def test_single_worker_lease_fences_old_owner_and_recovers_expired_job(sessions):
    from app.sync.worker import Worker
    now = datetime(2026,9,15)
    with sessions.begin() as db:
        db.add(WorkerLease(id=1, generation=0))
        db.add(SyncJob(id='j', type='full', requested_by='test', status='running', lease_generation=1, lease_expires_at=now-timedelta(seconds=1), create_time=now, update_time=now))
    a, b = Worker(sessions, None, owner='a'), Worker(sessions, None, owner='b')
    assert a.acquire(now) is True
    assert b.acquire(now) is False
    assert b.acquire(now+timedelta(minutes=3)) is True
    assert a.renew(now+timedelta(minutes=3)) is False
    b.recover(now+timedelta(minutes=3))
    with sessions() as db:
        job=db.get(SyncJob,'j')
        assert job.status == 'queued' and job.lease_generation == 2


def test_worker_failed_collection_does_not_publish_version(sessions):
    from app.sync.worker import Worker, utcnow
    from app.persistence.repositories import SqlSyncJobRepository
    class Collector:
        def collect(self, root=None, **kwargs): raise RuntimeError('FEISHU_API_ERROR')
    with sessions.begin() as db: db.add(WorkerLease(id=1, generation=0))
    job,_=SqlSyncJobRepository(sessions).submit('full', None, 'test', utcnow())
    worker=Worker(sessions, Collector())
    assert worker.acquire(utcnow())
    worker.step()
    with sessions() as db:
        assert db.get(DatasetState,1).data_version == 1
        job=db.get(SyncJob,job.id)
        assert job.error_code == 'FEISHU_API_ERROR'
        assert job.status == 'queued' and job.lease_expires_at > utcnow()


def test_stale_worker_cannot_rewrite_processed_event(sessions):
    from app.sync.worker import Worker, utcnow
    with sessions.begin() as db:
        db.add(WorkerLease(id=1,owner='new',generation=2,expires_at=utcnow()+timedelta(minutes=1)))
        db.add(EventInbox(event_id='e',event_type='contact.user.updated_v3',object_id='u',payload={},status='succeeded',received_at=utcnow()))
    old=Worker(sessions,None,owner='old'); old.generation=1
    old._fail_event('e')
    with sessions() as db: assert db.get(EventInbox,'e').status=='succeeded'
