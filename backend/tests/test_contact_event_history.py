import json
from types import SimpleNamespace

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
    from app.persistence.models import Department, SystemSetting
    from app.sync.worker import Worker, utcnow
    from app.sync.change_records import organization_changes
    with sessions.begin() as db:
        db.merge(SystemSetting(setting_key='reconcile_schedule', value='{"enabled": false}'))
        db.add(Department(id='d', feishu_department_id='d', name='A', sync_quality='complete'))
    for identifier, old, new, stamp in [('one', 'A', 'B', 1000), ('two', 'B', 'C', 2000)]:
        deliver(sessions, identifier, {'name': old}, {'open_department_id': 'd', 'name': new}, stamp)
    worker = Worker(sessions, object())
    assert worker.acquire(utcnow())
    assert worker.step() and worker.step()
    with sessions() as db:
        assert db.get(Department, 'd').name == 'C'
        for identifier in ('one', 'two'):
            result = organization_changes(db, object_type='department', event_id=identifier)
            assert len(result['data']) == 1
            assert detail(sessions, identifier)['processing']['method'] == 'event'
