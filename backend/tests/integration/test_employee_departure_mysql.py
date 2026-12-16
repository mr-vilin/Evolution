"""独立 MySQL 验证离职迁移、只读试算、幂等回填及降级保护。"""
import pytest
from alembic import command
from sqlalchemy import select, text

from app.directory.backfill_departures import backfill
from app.directory.organization import OrganizationService
from app.persistence.database import database_ready, schema_snapshot, session_factory
from app.persistence.models import DatasetState, EmployeeDepartureSnapshot
from app.persistence.read_service import SqlReadService
from app.persistence.schema_check import check_schema
from test_employee_departures import seed_history


def test_departure_backfill_and_downgrade(migration_database):
    engine, config = migration_database
    previous = '0036_wechat_db_conventions'
    command.upgrade(config, previous)
    sessions = session_factory(engine)
    with sessions.begin() as db:
        state = db.get(DatasetState, 1)
        state.initialization_status = 'complete'
        state.dataset_epoch = 'test'
        state.data_version = 1
        seed_history(db, False)
    with sessions.begin() as db:
        db.execute(text('SET TRANSACTION READ ONLY'))
        preview = backfill(db)
        assert preview['candidates'] == preview['both'] == 1
    before = schema_snapshot(engine)
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    command.downgrade(config, previous)
    assert schema_snapshot(engine) == before
    command.upgrade(config, 'head')
    with sessions.begin() as db:
        assert backfill(db) == preview
        assert backfill(db, apply=True, expected_version=1)['written'] == 1
    with sessions.begin() as db:
        assert backfill(db, apply=True, expected_version=2)['written'] == 0
        assert db.scalars(select(EmployeeDepartureSnapshot)).one().job_title == '店长'
    org = OrganizationService(sessions, SqlReadService(sessions, 'test'))
    assert org.employee('u')[0]['departure']['departments'][0]['name'] == '老店'
    with pytest.raises(RuntimeError, match='DEPARTURE_SNAPSHOT_NOT_EMPTY'):
        command.downgrade(config, previous)
    assert database_ready(engine)['schema'] == 'ready'
