from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from alembic import command
from sqlalchemy import select

from app.jd_tokens import parse_item, persist
from app.persistence.database import session_factory
from app.persistence.models import JdAuthorization, JdPushRecord


def test_concurrent_first_push_and_newer_token(migration_database):
    engine, config = migration_database
    command.upgrade(config, 'head')
    sessions = session_factory(engine)

    def push(created):
        item = parse_item(dict(appkey='AppA', venderId='100', time=created, expires_in=600,
                               token=f'test-token-{created}'), 1)
        persist(sessions, [item], 'test-key', dict(request_id=uuid4().hex, received_ms=999))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(push, [400, 100, 300, 400, 200, 400]))
    with sessions() as session:
        row, = session.scalars(select(JdAuthorization)).all()
        assert row.created_ms == 400 and row.expires_ms == 600400
        assert 'test-token-' not in row.ciphertext
        records = list(session.scalars(select(JdPushRecord)))
        assert len(records) == 6 and sum(r.result == 'duplicate' for r in records) == 2


def test_mysql_raw_body_migration_and_full_callback(migration_database):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from sqlalchemy import inspect
    from app.config import Settings, get_settings
    from app.dependencies import get_runtime
    from app.main import app
    from app.persistence.models import JdPushBody
    from app.persistence.schema_check import check_schema

    engine, config = migration_database
    command.upgrade(config, '0031_jd_tokens')
    command.upgrade(config, 'head')
    assert not check_schema(engine)['errors']
    sessions = session_factory(engine)
    key = 'test-receiver-key-32-characters-long'
    original = app.dependency_overrides.copy()
    app.dependency_overrides[get_settings] = lambda: Settings(session_secret='synthetic', jd_callback_key=key)
    app.dependency_overrides[get_runtime] = lambda: SimpleNamespace(sessions=sessions)
    try:
        with TestClient(app) as client:
            body = b'{"appkey":"A","venderId":"1","time":1,"expires_in":60,"token":"synthetic","appsecert":"fake"}'
            for raw, status in [(body, 200), (b'x' * (512 * 1024), 400)]:
                result = client.post('/callbacks/jd/token/' + key, content=raw, headers={'Content-Type': 'application/json'})
                assert result.status_code == status
                with sessions() as db:
                    assert db.get(JdPushBody, result.headers['X-Request-ID']).raw_body == raw
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original)
    command.downgrade(config, '0031_jd_tokens')
    assert not inspect(engine).has_table('jd_push_body')
    command.upgrade(config, 'head')
    assert inspect(engine).has_table('jd_push_body')
