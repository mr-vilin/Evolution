from test_contact_event_history import (
    test_new_publication_during_detail_read_forces_second_read as assert_competing_publication,
    test_worker_applies_two_renames_without_reading_latest_detail as assert_two_renames,
    test_queued_evidence_preserves_first_delivery_and_missing_sides as assert_first_delivery,
)


def test_contact_evidence(mysql_sessions):
    assert_first_delivery(mysql_sessions)


def test_contact_publications(mysql_sessions):
    assert_two_renames(mysql_sessions)


def test_competing_contact_publication(mysql_sessions):
    assert_competing_publication(mysql_sessions)


def test_event_during_uncommitted_initialization_is_discarded(migration_database):
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker
    from app.feishu.events import receive
    from app.persistence.models import DatasetState, EventInbox

    engine, config = migration_database
    command.upgrade(config, 'head')
    sessions = sessionmaker(bind=engine)
    payload = {'header': {'app_id': 'a', 'tenant_key': 't', 'event_id': 'during-publish',
                          'event_type': 'contact.department.deleted_v3'},
               'event': {'object': {'open_department_id': 'd'}}}
    with sessions.begin() as publisher, engine.connect() as receiver:
        state = publisher.get(DatasetState, 1)
        assert state.initialization_status == 'pending'
        state.initialization_status = 'complete'
        publisher.flush()
        receiver.execute(text('SET SESSION innodb_lock_wait_timeout = 2'))
        receiver.commit()
        assert receive(sessionmaker(bind=receiver), payload, 'a', 't') is None

    payload['header']['event_id'] = 'after-publish'
    receive(sessions, payload, 'a', 't')
    with sessions() as db:
        assert db.get(EventInbox, 'during-publish') is None
        assert db.get(EventInbox, 'after-publish').status == 'queued'
