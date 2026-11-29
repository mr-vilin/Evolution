from test_sync_persistence import sessions
from app.config import Settings
from app.persistence.models import SyncJob, SystemSetting, EventInbox
from sqlalchemy import select
import pytest


def test_listener_startup_and_reconnected_enqueue_one_reconcile_without_claiming_connected(sessions):
    from app.feishu.listener import Listener
    listener=Listener(sessions,Settings(feishu_app_id='a',feishu_app_secret='s',feishu_tenant_key='t',
                                       feishu_reconcile_on_startup=True,feishu_reconcile_on_reconnect=True))
    listener.starting()
    listener.starting()
    with sessions() as db:
        assert len(list(db.scalars(select(SyncJob)))) == 1
        assert 'degraded' in db.get(SystemSetting,'feishu_connection_observation').value
    listener.reconnected()
    with sessions() as db: assert len(list(db.scalars(select(SyncJob)))) == 1


def test_listener_callback_only_inboxes_and_never_swallows_persistence_failure(sessions):
    from app.feishu.listener import Listener
    listener=Listener(sessions,Settings(feishu_app_id='a',feishu_app_secret='s',feishu_tenant_key='t'))
    payload={'header':{'event_id':'e','event_type':'contact.user.created_v3','app_id':'a','tenant_key':'t'},'event':{'object':{'user_id':'u'}}}
    listener.receive(payload)
    listener.receive(payload)
    with sessions() as db: assert db.get(EventInbox,'e').status == 'queued'


@pytest.mark.parametrize('event_type,obj', [
    ('contact.user.updated_v3', {'user_id': 'u'}),
    ('contact.department.deleted_v3', {'open_department_id': 'd'}),
    ('contact.scope.updated_v3', {}),
    ('contact.user.created_v3', {}),
])
def test_listener_discards_events_until_initialization_commits(sessions, event_type, obj):
    from app.feishu.listener import Listener
    from app.persistence.models import DatasetState
    with sessions.begin() as db:
        state = db.get(DatasetState, 1)
        state.initialization_status = 'pending'
        state.coverage_status = 'complete'
    listener = Listener(sessions, Settings(feishu_app_id='a', feishu_app_secret='s', feishu_tenant_key='t',
                                           feishu_reconcile_on_startup=True, feishu_reconcile_on_reconnect=True))
    listener.starting()
    listener.reconnected()
    payload = {'header': {'event_id': 'before-init', 'event_type': event_type, 'app_id': 'a', 'tenant_key': 't'},
               'event': {'object': obj}}
    assert listener.receive(payload) is None
    with sessions() as db:
        assert list(db.scalars(select(SyncJob))) == []
        assert db.get(EventInbox, 'before-init') is None
        assert db.get(DatasetState, 1).coverage_status == 'complete'
        assert db.get(SystemSetting, 'coverage_invalidated') is None
        assert db.get(SystemSetting, 'feishu_last_event_received_at') is None

    with sessions.begin() as db:
        db.get(DatasetState, 1).initialization_status = 'complete'
    payload['header']['event_id'] = 'after-init'
    listener.receive(payload)
    listener.reconnected()
    with sessions() as db:
        assert list(db.scalars(select(EventInbox.event_id))) == ['after-init']
        status = 'queued' if obj or event_type == 'contact.scope.updated_v3' else 'failed'
        assert db.get(EventInbox, 'after-init').status == status
        if event_type == 'contact.scope.updated_v3':
            assert db.get(SystemSetting, 'coverage_invalidated').value == 'true'
        assert len(list(db.scalars(select(SyncJob)))) == 1


def test_listener_does_not_hide_unexpected_reconcile_failures(sessions, monkeypatch):
    from app.feishu.listener import Listener, SqlSyncJobRepository
    def fail(*args, **kwargs):
        raise RuntimeError('DATABASE_SCHEMA_INCOMPLETE')
    monkeypatch.setattr(SqlSyncJobRepository, 'submit', fail)
    listener = Listener(sessions, Settings(feishu_reconcile_on_startup=True))
    with pytest.raises(RuntimeError, match='DATABASE_SCHEMA_INCOMPLETE'):
        listener.starting()


@pytest.mark.parametrize('startup,reconnect', [(False, False), (True, False), (False, True), (True, True)])
@pytest.mark.parametrize('method,reason,health', [
    ('starting', 'listener:startup', 'degraded'),
    ('reconnected', 'listener:reconnected', 'connected'),
])
def test_listener_reconcile_switches_are_independent(sessions, startup, reconnect, method, reason, health):
    from app.feishu.listener import Listener
    listener = Listener(sessions, Settings(feishu_reconcile_on_startup=startup,
                                           feishu_reconcile_on_reconnect=reconnect))
    getattr(listener, method)()
    with sessions() as db:
        jobs = list(db.scalars(select(SyncJob)))
        enabled = startup if method == 'starting' else reconnect
        assert len(jobs) == int(enabled)
        if enabled:
            assert jobs[0].type == 'reconcile'
            assert jobs[0].requested_by == reason
        assert health in db.get(SystemSetting, 'feishu_connection_observation').value


def test_listener_defaults_skip_reconcile_but_continue_receiving_events(sessions, monkeypatch):
    from app.feishu.listener import Listener
    monkeypatch.delenv('FEISHU_RECONCILE_ON_STARTUP', raising=False)
    monkeypatch.delenv('FEISHU_RECONCILE_ON_RECONNECT', raising=False)
    settings = Settings(feishu_app_id='a', feishu_tenant_key='t')
    assert settings.feishu_reconcile_on_startup is False
    assert settings.feishu_reconcile_on_reconnect is False
    listener = Listener(sessions, settings)
    listener.starting()
    listener.reconnecting()
    listener.reconnected()
    listener.receive({'header': {'event_id': 'switches-off', 'event_type': 'contact.user.created_v3',
                                 'app_id': 'a', 'tenant_key': 't'},
                      'event': {'object': {'user_id': 'u'}}})
    with sessions() as db:
        assert list(db.scalars(select(SyncJob))) == []
        assert db.get(EventInbox, 'switches-off').status == 'queued'
        assert 'connected' in db.get(SystemSetting, 'feishu_connection_observation').value


@pytest.mark.parametrize('startup,reconnect', [('true', 'false'), ('false', 'true')])
def test_listener_reconcile_switches_load_from_environment(monkeypatch, startup, reconnect):
    monkeypatch.setenv('FEISHU_RECONCILE_ON_STARTUP', startup)
    monkeypatch.setenv('FEISHU_RECONCILE_ON_RECONNECT', reconnect)
    settings = Settings()
    assert settings.feishu_reconcile_on_startup is (startup == 'true')
    assert settings.feishu_reconcile_on_reconnect is (reconnect == 'true')


def test_event_status_uses_only_valid_event_time_and_configured_thresholds(sessions):
    from datetime import datetime, timedelta, timezone
    from app.feishu.health import event_connection_summary, save_event_monitor_config, EVENT_MONITOR_STARTED
    from app.feishu.listener import Listener

    settings = Settings(feishu_app_id='a', feishu_app_secret='s', feishu_tenant_key='t')
    listener = Listener(sessions, settings)
    listener.starting()
    with sessions() as db:
        started = datetime.fromisoformat(db.get(SystemSetting, EVENT_MONITOR_STARTED).value)
    listener.reconnected()
    listener.starting()
    with sessions() as db:
        assert datetime.fromisoformat(db.get(SystemSetting, EVENT_MONITOR_STARTED).value) == started
        assert event_connection_summary(settings, db, started)['status'] == 'warning'
        assert event_connection_summary(settings, db, started + timedelta(minutes=181))['status'] == 'disconnected'
    event = {'header': {'event_id': 'monitor-event', 'event_type': 'contact.user.updated_v3',
                        'app_id': 'a', 'tenant_key': 't'}, 'event': {'object': {'user_id': 'u'}}}
    listener.receive(event)
    with sessions() as db:
        last = datetime.fromisoformat(db.get(SystemSetting, 'feishu_last_event_received_at').value)
        assert event_connection_summary(settings, db, last + timedelta(minutes=60))['status'] == 'normal'
        assert event_connection_summary(settings, db, last + timedelta(minutes=180))['status'] == 'warning'
        assert event_connection_summary(settings, db, last + timedelta(minutes=181))['status'] == 'disconnected'
    listener.receive(event)
    save_event_monitor_config(sessions, {'normal_minutes': 30, 'disconnect_minutes': 60}, 'admin:test')
    with sessions() as db:
        assert datetime.fromisoformat(db.get(SystemSetting, 'feishu_last_event_received_at').value) == last
        assert event_connection_summary(settings, db, last + timedelta(minutes=31))['status'] == 'warning'
