from datetime import datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.dependencies import get_admin_identity, get_runtime
from app.main import app
from app.persistence.models import ChangeLog, Employee, SyncJob, SyncJobDetail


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
