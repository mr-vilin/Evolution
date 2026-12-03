"""每个调用方拥有独立进程、数据库连接池及飞书客户端。"""
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
import time
import uuid

import httpx
from alembic import command


def _chat(url, tenant, counter, gate, fail=False):
    from app.config import Settings
    from app.feishu.client import FeishuClient
    from app.persistence.database import create_mysql_engine, session_factory

    def respond(request):
        if request.url.path.endswith('/tenant_access_token/internal'):
            counter.append(tenant)
            time.sleep(.15)
            if fail:
                return httpx.Response(503)
            return httpx.Response(200, json={'code': 0, 'tenant_access_token': uuid.uuid4().hex, 'expire': 3600})
        return httpx.Response(200, json={'code': 0, 'data': {'name': '群'}})

    engine = create_mysql_engine(url)
    try:
        settings = Settings(feishu_app_id='app', feishu_app_secret='sample', feishu_tenant_key=tenant)
        with httpx.Client(transport=httpx.MockTransport(respond)) as http:
            api = FeishuClient.from_settings(settings, session_factory(engine), http=http)
            if gate:
                gate.wait(timeout=30)
            try:
                return api.chat('group')['name']
            except RuntimeError as exc:
                return str(exc)
    finally:
        engine.dispose()


def test_concurrent_refresh_restart_isolation_and_recovery(migration_database):
    from sqlalchemy import update
    from app.persistence.models import TenantToken

    engine, config = migration_database
    command.upgrade(config, 'head')
    url = os.environ['DATABASE_URL']
    ctx = multiprocessing.get_context('spawn')
    with ctx.Manager() as manager:
        counter = manager.list()
        def wave(expected):
            with ProcessPoolExecutor(max_workers=2, mp_context=ctx) as pool:
                gate = manager.Barrier(2)
                jobs = [pool.submit(_chat, url, 'A', counter, gate) for _ in range(2)]
                assert [job.result(timeout=60) for job in jobs] == ['群', '群']
            assert list(counter).count('A') == expected
        wave(1)
        wave(1)
        with engine.begin() as db:
            db.execute(update(TenantToken).values(expires_at=0))
        wave(2)
        assert _chat(url, 'B', counter, None, fail=True) == 'FEISHU_UNAVAILABLE'
        assert _chat(url, 'B', counter, None) == '群'
        assert _chat(url, 'B', counter, None) == '群'
        assert list(counter).count('B') == 2
