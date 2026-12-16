from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.dependencies import get_admin_identity, get_runtime
from app.main import app
from app.persistence.models import ChangeLog, Employee, SyncJob, SyncJobDetail
from app.sync.collector import Candidate, normalize_user
from app.sync.publisher import Publisher


def test_inactive_partial_updates_snapshot_the_retained_name_even_when_unchanged(sqlite_sessions):
    with sqlite_sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='原姓名', status='active'))
    for job_id in ('resigned', 'repeat'):
        with sqlite_sessions.begin() as db:
            db.add(SyncJob(id=job_id, type='reconcile', requested_by='schedule', status='running',
                           lease_generation=1, lease_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)))
        employee = normalize_user({'user_id': 'u', 'name': '未核实姓名', 'status': {'is_resigned': True}})
        candidate = Candidate(employees={'u': employee})
        Publisher(sqlite_sessions).publish(candidate, job_id, 1)
        with sqlite_sessions() as db:
            detail = db.query(SyncJobDetail).filter_by(job_id=job_id, object_id='u').one()
            assert detail.object_name == '原姓名'
            assert (detail.change_log_id is not None) == (job_id == 'resigned')
            assert db.get(Employee, 'u').name == '原姓名'


def test_historical_names_resolve_before_search_and_pagination_without_rewriting_details(sqlite_sessions):
    from app.admin.sync_views import job_details, job_result_page

    with sqlite_sessions.begin() as db:
        job = SyncJob(id='history', type='reconcile', requested_by='schedule', status='succeeded')
        db.add(job)
        db.flush()
        for key, name in [('a', '明细姓名'), ('b', None), ('c', '  '), ('d', None)]:
            db.add(SyncJobDetail(job_id=job.id, object_type='employee', object_id=key,
                                 object_name=name, status='succeeded'))
        for key in ('a', 'b', 'c'):
            db.add(Employee(id=key, feishu_user_id=key, name='档案姓名' + key, status='inactive'))
        for key, snapshot in [('a', '变更姓名a'), ('b', '变更姓名b'), ('log-only', None)]:
            db.add(ChangeLog(job_id=job.id, object_type='employee', object_id=key, source='feishu',
                             object_name=snapshot, before_data={'name': '离职前姓名'}, after_data={'status': 'inactive'},
                             committed_at=datetime(2026, 12, 1)))
        db.flush()
        rows = {row['object_id']: row['object_name'] for row in job_details(db, job.id)}
        assert rows == {'a': '明细姓名', 'b': '变更姓名b', 'c': '档案姓名c', 'd': 'd', 'log-only': '离职前姓名'}
        for keyword, expected in [('变更姓名', 'b'), ('档案姓名', 'c'), ('离职前', 'log-only')]:
            page = job_result_page(db, job, object_type='employee', change_type=None,
                                   keyword=keyword, page=1, page_size=1)
            assert page['meta']['total'] == 1
            assert page['data'][0]['object_name'] == rows[expected]
        assert db.query(SyncJobDetail).filter_by(object_id='b').one().object_name is None


def test_sync_job_results_paginate_filtered_rows_and_load_protected_raw_on_demand(sqlite_sessions, monkeypatch):
    now = datetime(2026, 12, 3, 1)
    with sqlite_sessions.begin() as db:
        db.add(SyncJob(id='job', type='full', requested_by='schedule', status='failed', attempt=2))
        db.add(SyncJob(id='other', type='subtree', requested_by='schedule', status='succeeded'))
        db.flush()
        db.add_all([
            SyncJobDetail(job_id='job', attempt=2, object_type='employee', object_id='member-1',
                          object_name='Match 1', status='succeeded'),
            SyncJobDetail(job_id='job', attempt=2, object_type='employee', object_id='member-2',
                          object_name='Match 2', status='succeeded'),
            SyncJobDetail(job_id='job', attempt=2, object_type='department', object_id='department',
                          object_name='Match department', status='succeeded'),
            SyncJobDetail(job_id='job', attempt=1, object_type='employee', object_id='stale',
                          object_name='Match stale', status='succeeded'),
            Employee(id='member-1', feishu_user_id='member-1', name='Match 1', avatar_url='/member.png',
                     field_readability={'mobile': 'hidden'}),
            ChangeLog(job_id='job', object_type='employee', object_id='member-1', source='feishu',
                      publication_id='batch-1', before_data={'mobile': '+8613800000010', 'name': 'Old'},
                      after_data={'mobile': '+8613800000011', 'name': 'New'}, committed_at=now),
            ChangeLog(job_id='job', object_type='membership', object_id='member-1', source='feishu',
                      publication_id='batch-1', before_data={'relations': []},
                      after_data={'relations': [['department', True, True]]}, committed_at=now),
            ChangeLog(job_id='job', object_type='employee', object_id='log-only', source='feishu',
                      before_data=None, after_data={'name': 'Match log'}, committed_at=now),
            ChangeLog(job_id='other', object_type='employee', object_id='member-1', source='feishu',
                      before_data=None, after_data={'name': 'Different task'}, committed_at=now),
        ])

    monkeypatch.setitem(app.dependency_overrides, get_admin_identity, lambda: SimpleNamespace(open_id='admin'))
    monkeypatch.setitem(app.dependency_overrides, get_runtime, lambda: SimpleNamespace(sessions=sqlite_sessions))
    with TestClient(app) as client:
        base = '/admin/api/sync/jobs/job'
        progress = client.get(base + '/progress').json()
        assert progress['data']['attempt'] == 2
        assert 'details' not in progress['data']
        params = {'object_type': 'employee', 'change_type': 'changed', 'keyword': 'mAtCh', 'page_size': 1}
        response = client.get(base + '/results', params=params)
        assert response.status_code == 200
        first = response.json()
        assert first['meta']['total'] == 2
        assert first['meta']['object_counts'] == {'employee': 3, 'department': 1}
        row, = first['data']
        assert row['object_id'] == 'member-1'
        assert row['avatar_url'] == '/member.png'
        assert row['change_type'] == 'update'
        assert row['has_raw_changes'] is True
        assert 'changes' not in row
        second = client.get(base + '/results', params={**params, 'page': 2}).json()
        assert [item['object_id'] for item in second['data']] == ['log-only']
        clamped = client.get(base + '/results', params={**params, 'page': 9}).json()
        assert clamped['meta']['page'] == 2
        assert clamped['data'] == second['data']

        raw = client.get(base + '/results/raw', params={'object_type': 'employee', 'object_id': 'member-1'})
        assert raw.status_code == 200
        employee, membership = raw.json()['data']
        assert [employee['object_type'], membership['object_type']] == ['employee', 'membership']
        assert employee['before']['mobile'] is None
        assert employee['after']['mobile'] is None
        assert employee['after']['name'] == 'New'
        assert client.get(base + '/results', params={'page_size': 101}).status_code == 422
        assert client.get('/admin/api/sync/jobs/missing/results').status_code == 404


def test_result_status_filters_before_paging_and_combines_with_other_filters(sqlite_sessions, monkeypatch):
    with sqlite_sessions.begin() as db:
        db.add(SyncJob(id='job', type='full', requested_by='schedule', status='succeeded'))
        db.flush()
        for i, status in enumerate(['succeeded', 'failed', 'pending', 'failed']):
            db.add(SyncJobDetail(job_id='job', object_type='employee', object_id=f'u{i}', status=status))
        db.add(SyncJobDetail(job_id='job', object_type='department', object_id='d', status='failed'))
    monkeypatch.setitem(app.dependency_overrides, get_admin_identity, lambda: SimpleNamespace(open_id='admin'))
    monkeypatch.setitem(app.dependency_overrides, get_runtime, lambda: SimpleNamespace(sessions=sqlite_sessions))
    with TestClient(app) as client:
        path = '/admin/api/sync/jobs/job/results'
        failed = client.get(path, params={'status': 'failed', 'page_size': 1, 'page': 2}).json()
        assert failed['meta']['total'] == 2
        assert failed['meta']['object_counts'] == {'employee': 4, 'department': 1}
        assert [row['object_id'] for row in failed['data']] == ['u3']
        for params, expected in [
            ({'status': 'failed', 'object_type': 'department'}, ['d']),
            ({'status': 'failed', 'keyword': 'u1'}, ['u1']),
            ({'status': 'pending'}, ['u2']),
            ({'status': 'succeeded', 'change_type': 'unchanged'}, ['u0']),
            ({'status': 'failed', 'change_type': 'changed'}, []),
        ]:
            assert [row['object_id'] for row in client.get(path, params=params).json()['data']] == expected
        assert client.get(path, params={'status': 'invalid'}).status_code == 422
