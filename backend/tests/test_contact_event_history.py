import json
from types import SimpleNamespace
import pytest

from app.admin.router import get_event
from app.config import Settings
from app.feishu.listener import Listener
from test_sync_persistence import sessions


def deliver(sessions, identifier, old, new, milliseconds, kind='department', action='updated'):
    from app.feishu.listener import event_dispatcher
    listener = Listener(sessions, Settings(feishu_app_id='a', feishu_tenant_key='t'))
    payload = {'schema': '2.0', 'header': {
        'event_id': identifier, 'event_type': f'contact.{kind}.{action}_v3',
        'app_id': 'a', 'tenant_key': 't', 'token': 'private-token', 'create_time': str(milliseconds),
    }, 'event': {'old_object': old, 'object': new}}
    event_dispatcher(listener)._do_without_validation(json.dumps(payload).encode())


def detail(sessions, identifier):
    return get_event(identifier, runtime=SimpleNamespace(sessions=sessions))['data']


def worker_for(sessions, collector):
    from app.persistence.models import SystemSetting
    from app.sync.worker import Worker, utcnow
    with sessions.begin() as db:
        db.merge(SystemSetting(setting_key='reconcile_schedule', value='{"enabled": false}'))
    worker = Worker(sessions, collector)
    assert worker.acquire(utcnow())
    return worker


def test_queued_evidence_preserves_first_delivery_and_missing_sides(sessions):
    deliver(sessions, 'one', {'name': 'A'}, {
        'open_department_id': 'd', 'name': 'B', 'future_field': None, 'orders': [],
    }, 1000)
    deliver(sessions, 'one', {'name': 'C'}, {'open_department_id': 'd', 'name': 'D'}, 2000)
    event = detail(sessions, 'one')
    assert event['status'] == 'queued'
    changes = {change['field']: change for change in event['changes']}
    assert changes['name'] == {'field': 'name', 'before': 'A', 'after': 'B'}
    assert changes['future_field'] == {'field': 'future_field', 'after': None}
    assert changes['orders'] == {'field': 'orders', 'after': []}
    assert 'private-token' not in json.dumps(event['payload'])


def test_worker_applies_two_renames_without_reading_latest_detail(sessions):
    from app.persistence.models import Department
    from app.sync.change_records import organization_changes
    with sessions.begin() as db:
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete'))
    for identifier, old, new, stamp in [('z-first', 'A', 'B', 1000), ('a-second', 'B', 'C', 2000)]:
        deliver(sessions, identifier, {'name': old}, {'open_department_id': 'd', 'name': new}, stamp)
    worker = worker_for(sessions, object())
    assert worker.step() and worker.step()
    with sessions() as db:
        assert db.get(Department, 'd').name == 'C'
        for identifier in ('z-first', 'a-second'):
            result = organization_changes(db, object_type='department', event_id=identifier)
            assert len(result['data']) == 1
            assert detail(sessions, identifier)['processing']['method'] == 'event'


@pytest.mark.parametrize('events,latest,expected_reads', [
    ([('B', 'C', 2000), ('A', 'B', 1000)], 'C', 2),
    ([('A', 'B', 1000), ('B', 'C', 1000)], 'C', 1),
    ([('A', 'B', 1000), ('B', 'A', 2000)], 'A', 1),
])
def test_conflicting_order_requires_current_detail(sessions, events, latest, expected_reads):
    from app.persistence.models import Department
    from app.sync.collector import Collector
    from unittest.mock import Mock
    with sessions.begin() as db:
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete'))
    api = Mock()
    api.detail.return_value = {'open_department_id': 'd', 'name': latest, 'parent_department_id': '0',
                               'status': {'is_deleted': False}}
    worker = worker_for(sessions, Collector(api, False))
    for n, (old, new, stamp) in enumerate(events):
        deliver(sessions, str(n), {'name': old}, {'open_department_id': 'd', 'name': new}, stamp)
    assert worker.step() and worker.step()
    with sessions() as db:
        assert db.get(Department, 'd').name == latest
    assert sum(c.args == ('department', 'd') for c in api.detail.call_args_list) == expected_reads
    for n, (old, new, _) in enumerate(events):
        assert {'field': 'name', 'before': old, 'after': new} in detail(sessions, str(n))['changes']


def test_sensitive_fields_and_custom_changes_are_masked_before_storage(sessions):
    from app.persistence.models import EventInbox
    old = {'custom_attrs': [{'id': 'x', 'value': 'secret1'}, {'id': 'y', 'value': 'unchanged'}]}
    new = {'user_id': 'u', 'mobile': '123456789', 'custom_attrs': [
        {'id': 'y', 'value': 'unchanged'}, {'id': 'x', 'value': 'secret2'}]}
    deliver(sessions, 'private', old, new, 1000, kind='user')
    with sessions() as db:
        stored = json.dumps(db.get(EventInbox, 'private').payload)
    assert all(value not in stored for value in ('secret1', 'secret2', 'unchanged', '123456789'))
    changes = {item['field']: item for item in detail(sessions, 'private')['changes']}
    assert 'custom_attrs.x' in changes and 'custom_attrs.y' not in changes
    assert changes['mobile'] == {'field': 'mobile', 'after': '已脱敏'}


def test_relation_event_and_departure_preserve_profile(sessions):
    from app.persistence.models import Department, Employee, EmployeeDepartment
    with sessions.begin() as db:
        for identifier in ('a', 'b'):
            db.add(Department(id=identifier, feishu_department_id=identifier, name=identifier, sync_quality='complete'))
        db.flush()
        db.add(Employee(id='u', feishu_user_id='u', name='A', mobile='1234',
                        primary_department_id='a', sync_quality='complete'))
        db.flush()
        db.add(EmployeeDepartment(employee_id='u', department_id='a', is_primary=True))
    worker = worker_for(sessions, object())
    def relation(identifier):
        return {'department_ids': [identifier], 'orders': [{'department_id': identifier, 'is_primary_dept': True}]}
    deliver(sessions, 'move', relation('a'), {'user_id': 'u', **relation('b')}, 1000, kind='user')
    assert worker.step()
    with sessions() as db:
        assert db.get(Employee, 'u').primary_department_id == 'b'
        assert db.get(EmployeeDepartment, ('u', 'b')).is_primary
    deliver(sessions, 'exit', {}, {'user_id': 'u', 'status': {'is_resigned': True}}, 2000, kind='user', action='deleted')
    assert worker.step()
    with sessions() as db:
        assert db.get(Employee, 'u').status == 'inactive'
        assert db.get(Employee, 'u').mobile == '1234'
        assert not db.get(EmployeeDepartment, ('u', 'b')).is_active


def test_new_publication_during_detail_read_forces_second_read(sessions):
    from app.persistence.models import Department
    from app.sync.collector import Candidate
    from app.sync.publisher import Publisher
    from unittest.mock import Mock
    def candidate(name):
        return Candidate(departments={'d': dict(id='d', feishu_department_id='d', parent_id=None,
            name=name, sync_quality='complete', status='active')})
    publisher = Publisher(sessions)
    publisher.publish(candidate('A'))
    def competing_read(*args):
        publisher.publish(candidate('C'))
        return candidate('B')
    collector = Mock(spec=['event'])
    collector.event.side_effect = competing_read
    worker = worker_for(sessions, collector)
    deliver(sessions, 'race', {}, {'open_department_id': 'd'}, 1000)
    assert worker.step()
    assert detail(sessions, 'race')['status'] == 'queued'
    with sessions() as db:
        assert db.get(Department, 'd').name == 'C'
    collector.event.side_effect = None
    collector.event.return_value = candidate('C')
    assert worker.step()
    assert detail(sessions, 'race')['status'] == 'succeeded'
    assert collector.event.call_count == 2


def test_retry_keeps_first_evidence_and_contradictory_delete_uses_detail(sessions):
    from app.admin.router import retry_event
    from app.persistence.models import Department
    from app.sync.collector import Candidate
    from unittest.mock import Mock
    with sessions.begin() as db:
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete'))
    collector = Mock(spec=['event'])
    collector.event.side_effect = RuntimeError('unavailable')
    worker = worker_for(sessions, collector)
    deliver(sessions, 'del', {}, {'open_department_id': 'd', 'status': {'is_deleted': False}},
            1000, action='deleted')
    initial = detail(sessions, 'del')['payload']
    assert worker.step()
    assert detail(sessions, 'del')['status'] == 'failed'
    retry_event('del', authorization=(SimpleNamespace(open_id='admin'), None),
                runtime=SimpleNamespace(sessions=sessions))
    collector.event.side_effect = None
    collector.event.return_value = Candidate(departments={'d': dict(id='d', feishu_department_id='d',
        parent_id=None, name='A', status='active', sync_quality='complete')})
    assert worker.step()
    event = detail(sessions, 'del')
    assert event['payload'] == initial and event['processing']['method'] == 'detail'
    assert event['attempts'] == 2
    with sessions() as db:
        assert db.get(Department, 'd').status == 'active'
