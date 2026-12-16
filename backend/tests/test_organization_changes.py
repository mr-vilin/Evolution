from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient
from app.sync.change_records import organization_changes
from app.dependencies import get_admin_identity, get_runtime
from app.main import app
from app.persistence.models import ChangeLog, SyncJob


def test_organization_changes_aggregates_membership_and_excludes_other_audits(sqlite_sessions):
    now = datetime(2026, 11, 27, 1)
    with sqlite_sessions.begin() as db:
        db.add(SyncJob(id='j1', type='reconcile', requested_by='schedule', status='succeeded'))
        db.flush()
        for index in range(7):
            db.add(ChangeLog(object_type='employee', object_id='u1', object_name='张三', source='feishu',
                             job_id='j1', publication_id=str(index), sync_source='reconcile',
                             before_data={'job_title': str(index)}, after_data={'job_title': str(index + 1)},
                             committed_at=now + timedelta(seconds=index)))
        db.add(ChangeLog(object_type='employee', object_id='u1', object_name='张三', source='feishu',
                         job_id='j1', publication_id='7', sync_source='reconcile',
                         before_data={'status': 'active'}, after_data={'status': 'inactive'},
                         committed_at=now + timedelta(seconds=7)))
        db.add(ChangeLog(object_type='membership', object_id='u1', source='feishu', job_id='j1',
                         publication_id='7', sync_source='reconcile',
                         before_data={'relations': [['d1', True, True]]},
                         after_data={'relations': [['d1', True, False]]},
                         committed_at=now + timedelta(seconds=7)))
        db.add(ChangeLog(object_type='employee', object_id='u2', source='feishu', sync_source='event',
                         event_id='e1', publication_id='event1', executor_name='系统',
                         before_data={'status': 'inactive'}, after_data={'status': 'active'},
                         committed_at=now + timedelta(seconds=8)))
        db.add(ChangeLog(object_type='employee', object_id='u2', source='feishu', sync_source='event',
                         before_data={'sync_quality': 'complete'}, after_data={'sync_quality': 'pending_verification'},
                         committed_at=now + timedelta(seconds=9)))
        db.add(ChangeLog(object_type='store', object_id='d1', source='admin', before_data={}, after_data={'is_store': True}, committed_at=now))
        db.add(ChangeLog(object_type='employee', object_id='u3', source='admin', before_data={}, after_data={'name': '本地操作'}, committed_at=now))
        db.add(ChangeLog(object_type='department', object_id='d1', source='feishu', job_id='j1',
                         before_data=None, after_data={'name': '运营部'}, committed_at=now))

    with sqlite_sessions() as db:
        all_rows = organization_changes(db, object_type='employee')
        assert all_rows['meta']['total'] == 9
        assert all_rows['data'][0]['action'] == 'reactivate'
        assert all_rows['data'][0]['event_id'] == 'e1'
        assert all_rows['data'][1]['action'] == 'deactivate'
        assert {item['field'] for item in all_rows['data'][1]['changes']} == {'status', 'membership:d1'}
        merged = all_rows['data'][1]
        exact = organization_changes(db, object_type='employee', record_id=merged['id'])
        assert exact['meta']['total'] == 1
        found, = exact['data']
        assert found['id'] == merged['id']
        assert found['changes'] == merged['changes']
        assert found['raw_records'] == merged['raw_records']
        assert len(merged['raw_records']) == 2
        assert organization_changes(db, object_type='employee', record_id=merged['raw_records'][0]['id'])['data'] == []
        groups = organization_changes(db, object_type='employee', view='grouped')
        assert [row['object_id'] for row in groups['data']] == ['u2', 'u1']
        assert groups['data'][1]['total'] == 8
        assert len(groups['data'][1]['records']) == 5
        history = organization_changes(db, object_type='employee', object_id='u1', page=2, page_size=5)
        assert history['meta']['total'] == 8
        assert len(history['data']) == 3
        filtered = organization_changes(db, object_type='employee', source='reconcile', action='deactivate')
        assert len(filtered['data']) == 1
        assert filtered['data'][0]['actor'] == '系统'
        assert organization_changes(db, object_type='department')['meta']['total'] == 1


def test_organization_changes_endpoint_restricts_enums(sqlite_sessions):
    app.dependency_overrides[get_admin_identity] = lambda: SimpleNamespace(open_id='admin')
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sqlite_sessions)
    try:
        client = TestClient(app)
        for params in ({'object_type': 'store'}, {'source': 'admin'}, {'action': 'delete'}, {'view': 'unknown'}):
            assert client.get('/admin/api/organization-changes', params=params).status_code == 422
        response = client.get('/admin/api/organization-changes')
        assert response.status_code == 200
        assert response.json()['meta']['total'] == 0
    finally:
        app.dependency_overrides.clear()

def test_event_publication_records_source_and_merges_new_employee_relationship(sqlite_sessions):
    from app.persistence.models import EventInbox
    from app.sync.collector import Candidate
    from app.sync.publisher import Publisher

    with sqlite_sessions.begin() as db:
        db.add(EventInbox(event_id='evt', event_type='contact.user.created_v3', object_id='u',
                          status='queued', payload={}, received_at=datetime(2026, 11, 27, 1)))

    candidate = Candidate(
        departments={'d': {'id': 'd', 'feishu_department_id': 'd', 'parent_id': None,
                           'name': '运营部', 'status': 'active', 'sync_quality': 'complete', 'is_root': False}},
        employees={'u': {'id': 'u', 'feishu_user_id': 'u', 'name': '新员工', 'status': 'active',
                         'sync_quality': 'complete', 'primary_department_id': 'd', 'department_ids': ['d']}},
    )
    Publisher(sqlite_sessions).publish(candidate, event_id='evt')
    with sqlite_sessions() as db:
        records = organization_changes(db, object_type='employee')
        assert records['meta']['total'] == 1
        record = records['data'][0]
        assert record['source'] == 'event'
        assert record['event_id'] == 'evt'
        assert record['object_name'] == '新员工'
        assert record['action'] == 'create'
        assert record['actor'] == '系统'
        assert any(change['field'] == 'membership:d' for change in record['changes'])
        assert record['department_change']['before'] == []
        assert record['department_change']['after'] == [{'id': 'd', 'name': '运营部', 'primary': True}]
        assert any(log['object_type'] == 'membership' for log in record['raw_records'])
def test_department_before_after_preserves_all_memberships_and_primary(sqlite_sessions):
    from app.persistence.models import Department, Employee

    now = datetime(2026, 11, 27, 1)
    with sqlite_sessions.begin() as db:
        for identifier, name in [('d1', '原主门店'), ('d2', '其他门店'), ('d3', '新主门店')]:
            db.add(Department(id=identifier, feishu_department_id=identifier, name=name))
        db.add(Employee(id='actor', feishu_user_id='actor', name='操作人',
                        avatar_url='https://example.test/avatar.png'))
        db.add(SyncJob(id='job', type='full', requested_by='admin:actor', status='succeeded'))
        db.flush()
        db.add(ChangeLog(object_type='employee', object_id='u1', source='feishu',
                         publication_id='p1', job_id='job', sync_source='full',
                         before_data={'primary_department_id': 'd1'}, after_data={'primary_department_id': 'd3'},
                         committed_at=now))
        db.add(ChangeLog(object_type='membership', object_id='u1', source='feishu',
                         publication_id='p1', job_id='job', sync_source='full',
                         before_data={'relations': [['d1', True, True], ['d2', False, True]]},
                         after_data={'relations': [['d3', True, True]]}, committed_at=now))
    with sqlite_sessions() as db:
        row = organization_changes(db, object_type='employee')['data'][0]
        assert row['department_change']['before'] == [
            {'id': 'd1', 'name': '原主门店', 'primary': True},
            {'id': 'd2', 'name': '其他门店', 'primary': False},
        ]
        assert row['department_change']['after'] == [{'id': 'd3', 'name': '新主门店', 'primary': True}]
        assert row['actor'] == '操作人'
        assert row['actor_is_user'] is True
        assert row['actor_avatar_url'] == 'https://example.test/avatar.png'
        assert len(row['raw_records']) == 2


def test_department_leader_display_resolves_current_employee_and_preserves_missing_id(sqlite_sessions):
    from app.persistence.models import Department, Employee

    with sqlite_sessions.begin() as db:
        db.add(Department(id='dep', feishu_department_id='dep', name='部门'))
        db.add(Employee(id='leader-local', feishu_user_id='leader-feishu', name='负责人',
                        avatar_url='https://example.test/leader.png'))
        db.add(ChangeLog(object_type='department', object_id='dep', source='feishu',
                         before_data={'leader_user_id': 'unknown'},
                         after_data={'leader_user_id': 'leader-feishu'}, committed_at=datetime(2026, 11, 27, 1)))
    with sqlite_sessions() as db:
        for view in ('all', 'grouped'):
            result = organization_changes(db, object_type='department', view=view)['data'][0]
            record = result['records'][0] if view == 'grouped' else result
            change = next(item for item in record['changes'] if item['field'] == 'leader_user_id')
            assert change['before'] == 'unknown'
            assert 'before_person' not in change
            assert change['after'] == 'leader-feishu'
            assert change['after_person'] == {'name': '负责人', 'avatar_url': 'https://example.test/leader.png'}
            assert record['raw_records'][0]['after']['leader_user_id'] == 'leader-feishu'


def test_feishu_event_query_and_associated_changes(sqlite_sessions):
    from app.persistence.models import Department, Employee, EventInbox

    now = datetime(2026, 11, 28, 1)
    payload = {'header': {'create_time': '1795827600000'}, 'object': {'user_id': 'u1'}}
    with sqlite_sessions.begin() as db:
        db.add_all([
            Employee(id='local-u1', feishu_user_id='u1', name='事件员工', field_readability={'mobile': 'readable'}, avatar_url='https://example.test/u1.png'),
            Department(id='local-d1', feishu_department_id='d1', name='事件部门'),
            EventInbox(event_id='e-older', event_type='contact.user.updated_v3', object_id='u1',
                       payload=payload, status='succeeded', attempts=1, received_at=now),
            EventInbox(event_id='e-latest', event_type='contact.scope.updated_v3', object_id='scope',
                       payload={'error_code': 'EVENT_PROCESSING_FAILED'}, status='failed', attempts=2,
                       received_at=now + timedelta(seconds=1)),
            EventInbox(event_id='e-tie', event_type='contact.department.updated_v3', object_id='d1',
                       payload={}, status='superseded', attempts=0, received_at=now + timedelta(seconds=1)),
        ])
        for object_type, object_id, event_id in [
            ('employee', 'u1', 'e-older'), ('department', 'd1', 'e-older'),
            ('employee', 'u2', 'e-latest'), ('employee', 'u3', None),
        ]:
            db.add(ChangeLog(object_type=object_type, object_id=object_id, source='feishu',
                             sync_source='event', event_id=event_id, before_data={'name': '旧名称'},
                             after_data={'name': '新名称', 'mobile': '12345678901'}, committed_at=now))

    app.dependency_overrides[get_admin_identity] = lambda: SimpleNamespace(open_id='admin')
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sqlite_sessions)
    try:
        client = TestClient(app)
        path = '/admin/api/sync/events'
        first = client.get(path, params={'page': 1, 'limit': 2}).json()
        assert first['meta']['total_count'] == 3
        assert [row['event_id'] for row in first['data']] == ['e-tie', 'e-latest']
        assert first['data'][0]['object_name'] == '事件部门'
        assert first['data'][1]['object_name'] is None
        person = client.get(path, params={'page': 1, 'keyword': 'u1'}).json()['data'][0]
        assert (person['object_name'], person['object_avatar_url']) == ('事件员工', 'https://example.test/u1.png')
        assert 'payload' not in first['data'][0]
        assert first['data'][1]['error_code'] == 'EVENT_PROCESSING_FAILED'
        assert client.get(path, params={'page': 2, 'limit': 2}).json()['data'][0]['event_id'] == 'e-older'
        assert client.get(path, params={'page': 1, 'sort': 'asc'}).json()['data'][0]['event_id'] == 'e-older'
        for params in (
            {'keyword': 'u1'}, {'keyword': 'e-old'}, {'event_type': 'contact.user.updated_v3'},
            {'keyword': ' 员工 '}, {'keyword': '事件', 'status': 'succeeded'},
            {'status': 'succeeded'}, {'received_before': '2026-11-28T01:00:00Z'},
        ):
            result = client.get(path, params={'page': 1, **params}).json()
            assert result['meta']['total_count'] == 1
            assert result['data'][0]['event_id'] == 'e-older'
        for page, expected in [(1, 'e-tie'), (2, 'e-older')]:
            result = client.get(path, params={'page': page, 'limit': 1, 'keyword': '事件'}).json()
            assert result['meta']['total_count'] == 2
            assert [row['event_id'] for row in result['data']] == [expected]
        department = client.get(path, params={'keyword': '部门'}).json()
        assert [row['event_id'] for row in department['data']] == ['e-tie']
        for keyword in ('%', '_'):
            assert client.get(path, params={'page': 1, 'keyword': keyword}).json()['meta']['total_count'] == 0
        assert client.get(path, params={'page': 1, 'received_after': '2026-11-28T01:00:00'}).status_code == 422
        assert client.get(path, params={'page': 1, 'received_after': '2026-11-29T00:00:00Z',
                                       'received_before': '2026-11-28T00:00:00Z'}).status_code == 422
        assert client.get(path, params={'page': 1, 'cursor': 'e-latest'}).status_code == 422
        legacy = client.get(path, params={'limit': 1}).json()
        assert legacy['data'][0]['event_id'] == 'e-latest'
        assert legacy['meta']['next_cursor'] == 'e-latest'
        assert client.get(path + '/e-older').json()['data']['payload'] == payload
        assert client.get(path + '/missing').status_code == 404
        for kind, identifier in [('employee', 'u1'), ('department', 'd1')]:
            records = client.get('/admin/api/organization-changes',
                                 params={'event_id': 'e-older', 'object_type': kind}).json()
            assert records['meta']['total'] == 1
            assert records['data'][0]['object_id'] == identifier
            assert records['data'][0]['event_id'] == 'e-older'
            record = records['data'][0]
            assert {'field': 'mobile', 'label': 'mobile', 'before': None, 'after': '12345678901'} in record['changes']
            assert record['raw_records'][0]['after']['mobile'] == '12345678901'
        assert client.get('/admin/api/organization-changes',
                          params={'event_id': 'e-tie'}).json()['meta']['total'] == 0
        with sqlite_sessions.begin() as db:
            db.get(Employee, 'local-u1').field_readability = {'mobile': 'unreadable'}
        hidden = client.get('/admin/api/organization-changes',
                            params={'event_id': 'e-older', 'object_type': 'employee'}).json()['data'][0]
        assert '12345678901' not in str(hidden)
        assert hidden['raw_records'][0]['after']['name'] == '新名称'

    finally:
        app.dependency_overrides.clear()


def test_admin_can_rename_and_clear_member_fields_on_historical_changes(sqlite_sessions):
    from app.dependencies import require_admin_write
    from app.persistence.models import Employee

    admin = SimpleNamespace(open_id='admin')
    with sqlite_sessions.begin() as db:
        db.add(Employee(id='boss', feishu_user_id='boss', name='新上级'))
        db.add(ChangeLog(object_type='employee', object_id='u', source='feishu',
                         before_data={'leader_user_id': 'old'}, after_data={'leader_user_id': 'boss'},
                         committed_at=datetime(2026, 12, 1)))
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sqlite_sessions)
    app.dependency_overrides[get_admin_identity] = lambda: admin
    path = '/admin/api/settings/change-field-labels/employee'
    try:
        client = TestClient(app)
        assert client.put(path, json={'labels': {}}).status_code in (401, 403)
        app.dependency_overrides[require_admin_write] = lambda: (admin, None)
        previous = {}
        for labels in ({'leader_user_id': '我的上级'}, {}):
            assert client.put(path, json={'labels': labels, 'previous': previous}).status_code == 200
            previous = labels
            assert client.get(path).json()['data'] == labels
            record, = client.get('/admin/api/organization-changes').json()['data']
            change, = record['changes']
            assert change['label'] == labels.get('leader_user_id', 'leader_user_id')
            assert change['after_person']['name'] == '新上级'
            assert change['before'] == 'old'
            assert client.put(path, json={'labels': {'a': '不同'}, 'previous': {'a': '过期'}}).status_code == 409
            assert client.get(path.replace('employee', 'department')).json()['data'] == {}
        assert client.put(path, json={'labels': {'a': ' '}, 'previous': {}}).status_code == 422
        assert client.put(path, json={'labels': {'a': '甲', ' a': '乙'}, 'previous': {}}).status_code == 422
    finally:
        app.dependency_overrides.clear()

def test_change_field_order_round_trip_conflict_and_legacy_updates(sqlite_sessions):
    from app.dependencies import require_admin_write

    admin = SimpleNamespace(open_id='admin')
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sqlite_sessions)
    app.dependency_overrides[get_admin_identity] = lambda: admin
    app.dependency_overrides[require_admin_write] = lambda: (admin, None)
    path = '/admin/api/settings/change-field-labels/employee'
    labels = {'2': '二', '1': '一', 'name': '姓名'}
    try:
        client = TestClient(app)
        assert client.put(path, json={'labels': labels, 'previous': {}}).status_code == 200
        order = ['name', '2', '1']
        body = {'labels': labels, 'previous': labels, 'previous_order': list(labels), 'field_order': order}
        assert client.put(path, json=body).status_code == 200
        assert client.put(path, json=body).status_code == 200
        assert client.get(path).json()['meta']['field_order'] == order
        assert client.get(path.replace('employee', 'department')).json()['meta']['field_order'] == []
        assert client.put(path, json={**body, 'field_order': list(labels)}).status_code == 409
        assert client.put(path, json={**body, 'field_order': ['1', '1', '2']}).status_code == 422
        assert client.put(path, json={'labels': {**labels, 'tel': '电话'}, 'previous': labels}).status_code == 200
        assert client.get(path).json()['meta']['field_order'] == order + ['tel']
    finally:
        app.dependency_overrides.clear()
