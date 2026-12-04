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
