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


@pytest.mark.parametrize('legacy', [False, True])
def test_literal_mask_text_and_legacy_placeholder(sessions, legacy):
    from app.persistence.models import Department, EventInbox
    from app.sync.collector import Candidate
    from unittest.mock import Mock

    with sessions.begin() as db:
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete', leaders=[], chat_id=''))
    deliver(sessions, 'marker', {'name': 'A'}, {'open_department_id': 'd', 'name': '已脱敏'}, 1000)
    if legacy:
        with sessions.begin() as db:
            row = db.get(EventInbox, 'marker')
            row.payload = {k: v for k, v in row.payload.items() if k != 'original_values'}
    collector = Mock(spec=['event'])
    collector.event.return_value = Candidate(departments={'d': dict(
        id='d', feishu_department_id='d', parent_id=None, name='B', status='active', sync_quality='complete')})
    assert worker_for(sessions, collector).step()
    assert collector.event.call_count == int(legacy)
    with sessions() as db:
        assert db.get(Department, 'd').name == ('B' if legacy else '已脱敏')
    assert detail(sessions, 'marker')['payload']['event']['object']['name'] == '已脱敏'


def test_worker_applies_two_renames_without_reading_latest_detail(sessions):
    from app.persistence.models import Department
    from app.sync.change_records import organization_changes
    with sessions.begin() as db:
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete', leaders=[], chat_id=''))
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
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete', leaders=[], chat_id=''))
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


def test_event_body_and_custom_changes_preserve_original_values(sessions):
    from app.persistence.models import Employee, EventInbox
    with sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='成员', field_readability={'mobile': 'readable'}))
    old = {'custom_attrs': [{'id': 'x', 'value': {'text': 'old'}}]}
    new = {'user_id': 'u', 'mobile': '123456789', 'custom_attrs': [
        {'id': 'x', 'value': {'text': 'new'}, 'type': 'TEXT'}],
        'unknown': [None, False, 0, '', {}, []]}
    deliver(sessions, 'raw', old, new, 1000, kind='user')
    body = {'object': new, 'old_object': old}
    with sessions() as db:
        assert db.get(EventInbox, 'raw').payload['event'] == body
    event = detail(sessions, 'raw')
    assert event['payload']['event'] == body
    changes = {item['field']: item for item in event['changes']}
    assert changes['custom_attrs.x'] == {'field': 'custom_attrs.x',
                                        'before': old['custom_attrs'][0], 'after': new['custom_attrs'][0]}
    assert changes['mobile'] == {'field': 'mobile', 'after': '123456789'}


def test_event_custom_labels_include_unchanged_fields_without_mutating_payload(sessions):
    from app.persistence.models import FeishuConnection, SystemSetting
    with sessions.begin() as db:
        db.add(FeishuConnection(id=1, status='connected', app_id='a', tenant_key='t',
                                custom_attrs={'store_attribute': 'C-store', 'permission_role': 'C-role'}))
        db.add(SystemSetting(setting_key='change_field_labels.employee',
                             value=json.dumps({'custom_attrs': '自定义字段', 'permission_role_name': '权限角色'})))
    store = {'id': 'C-store', 'type': 'TEXT', 'value': {'text': '加盟店'}}
    role = {'id': 'C-role', 'type': 'ENUMERATION', 'value': {'option_id': 'opt', 'option_value': '盟友'}}
    old = {'custom_attrs': [store]}
    new = {'user_id': 'u', 'custom_attrs': [store, role]}
    deliver(sessions, 'custom', old, new, 1000, kind='user')
    event = detail(sessions, 'custom')
    assert event['field_labels']['custom_attrs.C-store'] == '门店属性'
    assert event['field_labels']['custom_attrs.C-role'] == '权限角色'
    assert event['payload']['event'] == {'old_object': old, 'object': new}
    assert [item for item in event['changes'] if item['field'].startswith('custom_attrs.')] == [
        {'field': 'custom_attrs.C-role', 'after': role}]


def test_scope_event_keeps_groups_and_unknown_fields(sessions):
    from app.feishu.events import receive
    body = {'added': {'user_groups': [{'id': 'g'}], 'users': [{'union_id': 'u'}]},
            'removed': {'departments': [{'order': 0}]}, 'extra': {'value': False}}
    header = {'app_id': 'a', 'tenant_key': 't', 'event_id': 'scope', 'event_type': 'contact.scope.updated_v3'}
    receive(sessions, {'header': header, 'event': body}, 'a', 't')
    assert detail(sessions, 'scope')['payload']['event'] == body


@pytest.mark.parametrize('hide_mobile', [False, True])
def test_relation_event_and_departure_preserve_profile(sessions, hide_mobile):
    from app.persistence.models import Department, Employee, EmployeeDepartment
    with sessions.begin() as db:
        for identifier in ('a', 'b'):
            db.add(Department(id=identifier, feishu_department_id=identifier, name=identifier, sync_quality='complete'))
        db.flush()
        db.add(Employee(id='u', feishu_user_id='u', name='A', mobile='1234', field_readability={'mobile': 'readable'},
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
    departure = {'user_id': 'u', 'status': {'is_resigned': True}}
    if hide_mobile:
        departure['mobile_visible'] = False
    deliver(sessions, 'exit', {'mobile': '1234'}, departure, 2000, kind='user', action='deleted')
    if hide_mobile:
        assert '1234' not in str(detail(sessions, 'exit')['payload'])
        assert '1234' not in str(detail(sessions, 'exit')['changes'])
    assert worker.step()
    with sessions() as db:
        assert db.get(Employee, 'u').status == 'inactive'
        assert db.get(Employee, 'u').mobile == (None if hide_mobile else '1234')
        assert not db.get(EmployeeDepartment, ('u', 'b')).is_active


@pytest.mark.parametrize(('response', 'expected', 'state'), [
    ({'enterprise_email': 'new@example.test'}, 'new@example.test', 'readable'),
    ({'enterprise_email': ''}, None, 'readable'),
    ({}, None, 'not_collected'),
    ({'enterprise_email': 12}, None, 'unreadable'),
    ({'name': None}, None, 'not_collected'),
    (None, 'old@example.test', 'readable'),
])
def test_enterprise_email_event_uses_member_detail_and_never_falls_back(sessions, response, expected, state):
    from unittest.mock import Mock
    from app.persistence.models import Employee
    from app.persistence.read_service import SqlReadService
    from app.sync.collector import Collector

    with sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='成员', email='old@example.test',
                        field_readability={'enterprise_email': 'readable'}, sync_quality='complete'))
    api = Mock()
    if response is None:
        api.detail.side_effect = RuntimeError('FEISHU_DETAIL_MISSING')
    else:
        api.detail.return_value = {'user_id': 'u', 'name': '成员', 'email': 'work@example.test',
                                   'status': {'is_resigned': False, 'is_activated': False},
                                   'department_ids': [], **response}
    deliver(sessions, 'mail', {'enterprise_email': 'old@example.test'},
            {'user_id': 'u', 'enterprise_email': 'event@example.test'}, 1000, kind='user')
    assert worker_for(sessions, Collector(api, False)).step()
    person, _ = SqlReadService(sessions, 's' * 32).get_employee('u')
    assert (person['email'], person['field_readability']['email']) == (expected, state)
    if expected == 'new@example.test':
        from app.sync.change_records import organization_changes
        assert detail(sessions, 'mail')['field_labels']['enterprise_email'] == '企业邮箱'
        with sessions() as db:
            records = organization_changes(db, object_type='employee', event_id='mail')['data']
        assert next(item for item in records[0]['changes'] if item['field'] == 'email')['label'] == '企业邮箱'


@pytest.mark.parametrize('response,expected,state', [
    ({'assign_info': [{'i18n_name': {'zh_cn': '新席位'}}]}, ['新席位'], 'readable'),
    ({'assign_info': []}, [], 'readable'),
    ({'assign_info': [None, {'product_name': '  '}]}, None, 'unreadable'),
    ({'assign_info': 'invalid'}, None, 'unreadable'),
    ({}, None, 'not_collected'),
    ({'name': None}, None, 'not_collected'),
    (None, ['旧席位'], 'readable'),
])
def test_seat_event_uses_verified_detail_and_withdraws_unavailable_names(sessions, response, expected, state):
    from unittest.mock import Mock
    from app.persistence.models import Employee
    from app.sync.collector import Collector

    with sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='成员', seat_names=['旧席位'],
                        field_readability={'seat_names': 'readable'}, sync_quality='complete'))
    api = Mock()
    if response is None:
        api.detail.side_effect = RuntimeError('FEISHU_DETAIL_MISSING')
    else:
        api.detail.return_value = {'user_id': 'u', 'name': '成员', 'department_ids': [],
                                   'status': {'is_resigned': False, 'is_activated': False}, **response}
    deliver(sessions, 'seat', {'assign_info': []},
            {'user_id': 'u', 'assign_info': [{'product_name': '事件值'}]}, 1000, kind='user')
    assert worker_for(sessions, Collector(api)).step()
    api.detail.assert_called_once_with('user', 'u')
    with sessions() as db:
        person = db.get(Employee, 'u')
        assert (person.seat_names, person.field_readability['seat_names']) == (expected, state)


@pytest.mark.parametrize('bad_field', [None, 'department_ids', 'name'])
def test_detail_revokes_mobile_even_if_other_employee_facts_are_deferred(sessions, bad_field):
    from app.persistence.models import Employee, PendingFact
    from app.sync.collector import Collector
    from unittest.mock import Mock

    with sessions.begin() as db:
        db.add(Employee(id='u', feishu_user_id='u', name='成员', mobile='1234',
                        field_readability={'mobile': 'readable'}, sync_quality='complete'))
    raw = {'user_id': 'u', 'name': '成员', 'mobile_visible': False, 'mobile': '1234',
           'status': {'is_resigned': False, 'is_activated': False}, 'department_ids': []}
    if bad_field == 'department_ids':
        raw.update(department_ids=['unresolved'], orders=[{'department_id': 'unresolved', 'is_primary_dept': True}])
    if bad_field == 'name':
        raw.pop('name')
    api = Mock()
    def detail_response(kind, identifier):
        if kind == 'department':
            raise RuntimeError('FEISHU_DETAIL_MISSING')
        return raw
    api.detail.side_effect = detail_response
    deliver(sessions, 'hide', {}, {'user_id': 'u', 'mobile_visible': False}, 1000, kind='user')
    assert worker_for(sessions, Collector(api, False)).step()
    with sessions() as db:
        person = db.get(Employee, 'u')
        assert person.mobile is None and person.field_readability['mobile'] == 'unreadable'
        assert (db.get(PendingFact, ('employee', 'u')) is not None) == (bad_field is not None)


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
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete', leaders=[], chat_id=''))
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


def test_detail_resolves_local_subjects_and_people_without_changing_payload(sessions):
    from app.persistence.models import Department, Employee
    with sessions.begin() as db:
        db.add(Department(id='local-d', feishu_department_id='d', name='研发部'))
        db.add(Employee(id='local-u', feishu_user_id='u', open_id='ou-u', name='员工',
                        avatar_url='https://example.test/u.png'))
    old = {'leaders': [{'leaderID': 'ou-u', 'leaderType': 2}]}
    new = {'open_department_id': 'd', 'leader_user_id': 'unknown', 'leaders': []}
    deliver(sessions, 'department', old, new, 1000)
    event = detail(sessions, 'department')
    assert event['object_name'] == '研发部'
    person = {'name': '员工', 'avatar_url': 'https://example.test/u.png'}
    assert event['people']['open_id'] == {'ou-u': person}
    assert event['payload']['event'] == {'object': new, 'old_object': old}
    deliver(sessions, 'person', {}, {'user_id': 'u'}, 1000, kind='user')
    employee = detail(sessions, 'person')
    assert (employee['object_name'], employee['object_avatar_url']) == ('员工', person['avatar_url'])


def test_member_event_department_change_resolves_names_and_preserves_payload(sessions):
    from app.persistence.models import Department
    with sessions.begin() as db:
        db.add_all([
            Department(id='local-a', feishu_department_id='od-a', name='A 门店'),
            Department(id='local-z', feishu_department_id='od-z', name='Z 门店', status='inactive'),
        ])

    old = {
        'department_ids': ['od-a', 'od-z'],
        'orders': [{'department_id': 'od-a'}, {'department_id': 'od-z', 'is_primary_dept': True}],
    }
    new = {
        'user_id': 'u',
        'department_ids': ['od-z', 'od-a', 'od-unknown'],
        'orders': [{'department_id': 'od-z'}, {'department_id': 'od-a', 'is_primary_dept': True}],
    }
    deliver(sessions, 'member-moved', old, new, 1000, kind='user')
    event = detail(sessions, 'member-moved')
    assert event['department_change'] == {
        'before': [
            {'id': 'od-z', 'name': 'Z 门店', 'primary': True},
            {'id': 'od-a', 'name': 'A 门店', 'primary': False},
        ],
        'after': [
            {'id': 'od-a', 'name': 'A 门店', 'primary': True},
            {'id': 'od-z', 'name': 'Z 门店', 'primary': False},
            {'id': 'od-unknown', 'name': 'od-unknown', 'primary': False},
        ],
    }
    assert event['payload']['event'] == {'old_object': old, 'object': new}

    deliver(sessions, 'member-sorted', old, {
        'user_id': 'u', 'department_ids': ['od-z', 'od-a'],
        'orders': [{**order, 'department_order': 2} for order in reversed(old['orders'])],
    }, 2000, kind='user')
    assert detail(sessions, 'member-sorted')['department_change'] is None

    deliver(sessions, 'member-created', {}, {
        'user_id': 'u', 'orders': [{'department_id': 'od-z', 'is_primary_dept': True}],
    }, 3000, kind='user', action='created')
    assert detail(sessions, 'member-created')['department_change'] == {
        'before': [], 'after': [{'id': 'od-z', 'name': 'Z 门店', 'primary': True}],
    }
