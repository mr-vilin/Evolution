from datetime import datetime
import pytest
from sqlalchemy import select, event

from app.directory.backfill_departures import backfill
from app.directory.organization import OrganizationService
from app.persistence.models import ChangeLog, DatasetState, Department, Employee, EmployeeDepartureSnapshot as Snapshot
from app.persistence.read_service import SqlReadService
from app.sync.collector import Candidate, normalize_user
from app.sync.publisher import Publisher
from test_contact_event_history import deliver
from test_organization_http import organization_client
from test_task2_inactive_relations import seed_relations, inactive


def active(title):
    return normalize_user({'user_id': 'u', 'name': '成员', 'department_ids': ['c', 'x'],
                           'orders': [{'department_id': 'c', 'is_primary_dept': True}],
                           'status': {'is_resigned': False}, 'job_title': title})


def test_deactivate_before_department_change_and_rehire(organization_client):
    client, sessions = organization_client
    publisher = Publisher(sessions)
    publisher.publish(Candidate(employees={'u': active('店长')}))
    left = normalize_user({'user_id': 'u', 'name': '成员', 'department_ids': [],
                           'status': {'is_resigned': True}, 'job_title': '离职后覆盖'})
    publisher.publish(Candidate(full=True, departments={
        'c': {'id': 'c', 'parent_id': 'x', 'name': '改名后', 'status': 'inactive'}
    }, employees={'u': left}))
    publisher.publish(Candidate(employees={'u': left}))
    detail = client.get('/admin/api/employees/u').json()
    snapshot = detail['data']['departure']
    assert snapshot['job_title'] == '店长'
    assert snapshot['primary_department_id'] == 'c'
    assert snapshot['departments'][0]['path'] == ['组织', '总部', '区域', '人民路店']
    assert [item['id'] for item in snapshot['departments']] == ['c', 'x']
    assert snapshot['source'] == 'publication' and snapshot['detected_at'].endswith('Z')
    assert detail['data']['department_ids'] == [] and detail['data']['stores'] == []
    params = dict(department_id='0', dataset_epoch='e', data_version=detail['meta']['data_version'])
    page = client.get('/admin/api/organization/employees', params={**params, 'view_status': 'resigned'}).json()
    assert page['data'][0]['departure'] == snapshot
    assert client.get('/admin/api/organization/employees', params=params).json()['data'] == []
    assert 'departure' not in SqlReadService(sessions, 's' * 32).get_employee('u')[0]
    publisher.publish(Candidate(departments={'c': {'id': 'c', 'parent_id': 'x', 'status': 'active'}},
                                employees={'u': active('主管')}))
    assert 'departure' not in client.get('/admin/api/employees/u').json()['data']
    publisher.publish(Candidate(employees={'u': inactive()}))
    assert client.get('/admin/api/employees/u').json()['data']['departure']['job_title'] == '主管'
    with sessions() as db:
        assert list(db.scalars(select(Snapshot.job_title).order_by(Snapshot.id))) == ['店长', '主管']


def test_event_snapshot_contains_only_assignment(sqlite_sessions):
    seed_relations(sqlite_sessions)
    with sqlite_sessions.begin() as db:
        person = db.get(Employee, 'u')
        person.job_title = '经理'
        person.permission_role_name = '盟友'
        person.store_attribute_name = '加盟店'
        person.employee_type_name = '兼职'
        person.mobile = 'secret'
        person.seat_names = ['专业版']
        person.field_readability = {'seat_names': 'readable'}
    deliver(sqlite_sessions, 'deleted', {}, {'user_id': 'u', 'status': {'is_resigned': True}}, 1000, 'user', 'deleted')
    Publisher(sqlite_sessions).publish(None, event_id='deleted')
    with sqlite_sessions() as db:
        snapshot = db.scalars(select(Snapshot)).one()
        assert snapshot.event_id == 'deleted' and snapshot.job_title == '经理'
        assert 'mobile' not in snapshot.profile and 'email' not in snapshot.profile
        assert 'seat_names' not in snapshot.profile
        assert db.get(Employee, 'u').seat_names is None
        assert snapshot.profile['permission_role_name'] == '盟友'
        assert snapshot.profile['employee_type_name'] == '兼职'
        assert snapshot.profile['store_attribute_name'] == '加盟店'


def test_snapshot_and_employee_roll_back_together(sqlite_sessions):
    seed_relations(sqlite_sessions)

    def reject(mapper, connection, target):
        if target.object_type == 'membership':
            raise RuntimeError('rollback')

    event.listen(ChangeLog, 'before_insert', reject)
    try:
        with pytest.raises(RuntimeError, match='rollback'):
            Publisher(sqlite_sessions).publish(Candidate(employees={'u': inactive()}))
    finally:
        event.remove(ChangeLog, 'before_insert', reject)
    with sqlite_sessions() as db:
        assert db.scalar(select(Snapshot)) is None
        assert db.get(Employee, 'u').status == 'active'


def test_initial_resigned_and_exit_only_never_show_snapshot(sqlite_sessions):
    seed_relations(sqlite_sessions)
    Publisher(sqlite_sessions).publish(Candidate(employees={
        'u': normalize_user({'user_id': 'u', 'name': '成员', 'status': {'is_exited': True}}),
        'v': normalize_user({'user_id': 'v', 'name': '初次离职', 'status': {'is_resigned': True}}),
    }))
    org = OrganizationService(sqlite_sessions, SqlReadService(sqlite_sessions, 's' * 32))
    for key in ('u', 'v'):
        assert 'departure' not in org.employee(key)[0]
    with sqlite_sessions() as db:
        assert backfill(db)['candidates'] == 0


def seed_history(db, cleared):
    db.add(Department(id='a', feishu_department_id='a', name='新名称'))
    # 迁移演练也用这组数据，只插入 0036 已存在的列。
    db.execute(Employee.__table__.insert().values(
        id='u', feishu_user_id='u', name='离职人员', status='inactive', is_resigned=True))
    def log(kind, pub, before, after):
        db.add(ChangeLog(source='feishu', object_id='a' if kind == 'department' else 'u', object_type=kind,
                         publication_id=pub, before_data=before, after_data=after, committed_at=datetime(2026, 1, 2)))
    log('employee', 'join', None, {'status': 'active', 'primary_department_id': 'a', 'job_title': '店长'})
    if cleared:
        log('employee', 'clear', {'job_title': '店长'}, {'job_title': None})
    log('department', 'leave', {'name': '老店'}, {'name': '临时名'})
    log('employee', 'leave', {'status': 'active'}, {'status': 'inactive', 'is_resigned': True})
    log('membership', 'leave', {'relations': [['a', True, True]]}, {'relations': [['a', True, False]]})
    log('department', 'later', {'name': '临时名'}, {'name': '新名称'})
    log('employee', 'later', {'job_title': None}, {'job_title': '离职后补写'})


@pytest.mark.parametrize('cleared', [True, False])
def test_backfill_only_uses_last_trusted_fields_and_is_idempotent(sqlite_sessions, cleared):
    with sqlite_sessions.begin() as db:
        seed_history(db, cleared)
    with sqlite_sessions.begin() as db:
        report = backfill(db)
        assert report['written'] == 0 and report['primary_department'] == 1
        assert report['job_title'] == int(not cleared)
        assert db.scalar(select(Snapshot)) is None
        with pytest.raises(RuntimeError, match='DATA_VERSION_CHANGED'):
            backfill(db, apply=True, expected_version=0)
        assert backfill(db, apply=True, expected_version=1)['written'] == 1
    with sqlite_sessions.begin() as db:
        assert backfill(db, apply=True, expected_version=2)['written'] == 0
        assert db.get(DatasetState, 1).data_version == 2
        snapshot = db.scalars(select(Snapshot)).one()
        assert snapshot.job_title == (None if cleared else '店长')
        assert snapshot.departments[0]['name'] == '老店'
        assert snapshot.source == 'history'
