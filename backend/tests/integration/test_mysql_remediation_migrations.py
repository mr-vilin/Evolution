"""仅对显式提供的独立 MySQL 8.4 测试实例创建可丢弃随机库。"""
from io import StringIO
import hashlib

from alembic import command
import pytest
from sqlalchemy import event, text

from app.persistence.database import database_ready, schema_snapshot, session_factory
from app.persistence.repositories import SqlIdentityRepository
from app.persistence.schema_check import check_schema


def test_mysql_comment_roundtrip_and_full_alignment(migration_database):
    engine, config = migration_database
    command.upgrade(config, '0005_sync_job_ledger')
    before = schema_snapshot(engine)
    command.upgrade(config, '0006_column_comments')
    command.downgrade(config, '0005_sync_job_ledger')
    assert schema_snapshot(engine) == before
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    assert database_ready(engine)['schema'] == 'ready'
    engine.dispose()  # 强制重连，验证新连接同样配置会话参数。
    assert check_schema(engine)['errors'] == []


def test_wechat_downgrade_preflights_data_before_altering_schema(migration_database):
    engine, config = migration_database
    command.upgrade(config, 'head')
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO wechat_miniprogram "
            "(appid, name, token_mode, credential_ciphertext, is_orders_enabled, shipping_time, schedule_updated_at) "
            "VALUES ('wx1234567890abcdef', '演练小程序', 'secret', 'fixture', 1, '22:00:00', UTC_TIMESTAMP())"
        ))
    before = schema_snapshot(engine)

    with pytest.raises(RuntimeError, match='WECHAT_MINIPROGRAM_DOWNGRADE_EVIDENCE'):
        command.downgrade(config, '0034_cost_collection')

    assert schema_snapshot(engine) == before
    assert database_ready(engine)['schema'] == 'ready'

    command.downgrade(config, '0035_wechat_miniprogram')
    with engine.connect() as connection:
        record = connection.execute(text('SELECT orders_enabled, shipping_time FROM wechat_miniprogram')).one()
        assert tuple(record) == (1, '22:00')
    command.upgrade(config, 'head')
    assert schema_snapshot(engine) == before
    assert check_schema(engine)['errors'] == []


def test_shipping_retry_migration_never_queues_old_failures(migration_database):
    engine, config = migration_database
    previous = '0038_wechat_notifications'
    command.upgrade(config, previous)
    with engine.begin() as db:
        db.execute(text("INSERT INTO wechat_shipping_run (appid,business_date,started_at,status,inputs) "
                        "VALUES ('wx1234567890abcdef','2026-01-01',UTC_TIMESTAMP(),'failed',JSON_OBJECT())"))
    before = schema_snapshot(engine)
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.begin() as db:
        assert tuple(db.execute(text("SELECT status,retry_at,executions FROM wechat_shipping_run")).one()) == (
            'failed', None, None)
        db.execute(text("UPDATE wechat_shipping_run SET executions=JSON_ARRAY()"))
    with pytest.raises(RuntimeError, match="WECHAT_SHIPPING_RETRY_HISTORY_IN_USE"):
        command.downgrade(config, previous)
    with engine.begin() as db:
        db.execute(text("UPDATE wechat_shipping_run SET executions=NULL"))
    command.downgrade(config, previous)
    assert schema_snapshot(engine) == before


SVG_MISSING = [f'svg_{suffix}.missing_table' for suffix in ('api_call', 'inspection', 'prompt', 'sender')]


def test_employee_seats_preserve_rows_and_protect_synced_names(migration_database):
    from app.persistence.models import Employee

    engine, config = migration_database
    previous = '0042_svg_alerts'
    command.upgrade(config, previous)
    with engine.begin() as db:
        db.execute(text("""INSERT INTO employee
            (id, feishu_user_id, name, status, sync_quality, primary_store_status)
            VALUES ('u','u','测试成员','active','complete','unknown')"""))
    before = schema_snapshot(engine)
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.connect() as db:
        assert tuple(db.execute(text('SELECT name, seat_names FROM employee')).one()) == ('测试成员', None)
    command.downgrade(config, previous)
    assert schema_snapshot(engine) == before
    command.upgrade(config, 'head')
    sessions = session_factory(engine)
    with sessions.begin() as db:
        db.get(Employee, 'u').seat_names = ['旗舰版', '会议']
    with sessions() as db:
        assert db.get(Employee, 'u').seat_names == ['旗舰版', '会议']
    with pytest.raises(RuntimeError, match='EMPLOYEE_SEATS_IN_USE'):
        command.downgrade(config, previous)
    assert check_schema(engine)['errors'] == []


def test_svg_migration_preserves_nonempty_tables(migration_database):
    engine, config = migration_database
    command.upgrade(config, 'head')
    with engine.begin() as db:
        db.execute(text("INSERT INTO svg_sender (name,secret_hash) VALUES ('合成测试','fixture')"))
    with pytest.raises(RuntimeError, match='SVG_HISTORY_IN_USE'):
        command.downgrade(config, '0040_wechat_comment_alignment')
    assert check_schema(engine)['errors'] == []


def test_wechat_comment_alignment_repairs_only_metadata(migration_database):
    engine, config = migration_database
    command.upgrade(config, '0039_wechat_shipping_retry')
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE wechat_api_call COMMENT = '微信小程序管理接口调用审计'"))
        connection.execute(text("ALTER TABLE wechat_miniprogram COMMENT = '微信小程序登记'"))
        connection.execute(text("ALTER TABLE wechat_shipping_attempt COMMENT = '微信小程序逐单上报回查凭据'"))
        connection.execute(text("ALTER TABLE wechat_shipping_run COMMENT = '微信小程序订单上报任务执行记录'"))
        connection.execute(text(
            "ALTER TABLE wechat_api_call MODIFY COLUMN status_code INT UNSIGNED NULL COMMENT ''"
        ))
        for column in ('processed', 'succeeded', 'failed', 'unconfirmed'):
            connection.execute(text(
                f"ALTER TABLE wechat_shipping_run MODIFY COLUMN {column} INT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''"
            ))
    assert check_schema(engine)['errors'] == [
        'employee.columns',
        'schema.version',
        *SVG_MISSING,
        'wechat_api_call.comment',
        'wechat_api_call.status_code.comment',
        'wechat_miniprogram.comment',
        'wechat_shipping_attempt.comment',
        'wechat_shipping_run.comment',
        'wechat_shipping_run.failed.comment',
        'wechat_shipping_run.processed.comment',
        'wechat_shipping_run.succeeded.comment',
        'wechat_shipping_run.unconfirmed.comment',
    ]

    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT COUNT(*) FROM wechat_shipping_run"
        )).scalar_one() == 0

    command.downgrade(config, '0039_wechat_shipping_retry')
    assert check_schema(engine)['errors'] == ['employee.columns', 'schema.version', *SVG_MISSING]
    assert schema_snapshot(engine)['tables']['wechat_api_call']['comment'] == (
        '微信小程序管理接口调用审计。UUID 是服务端生成的审计事件标识'
    )

    # 正式库等已对齐的 0039 只应推进版本，禁止重写表或列。
    def reject_ddl(conn, cursor, statement, parameters, context, executemany):
        assert not statement.lstrip().upper().startswith('ALTER TABLE')

    event.listen(type(engine), 'before_cursor_execute', reject_ddl)
    try:
        command.upgrade(config, '0040_wechat_comment_alignment')
    finally:
        event.remove(type(engine), 'before_cursor_execute', reject_ddl)
    # 后续 SVG 迁移需要独立修改 SVG 表，不属于 0040 的无操作断言。
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []


def test_shipping_retry_mysql_claim_and_manual_request_race(migration_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, time, timedelta
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.persistence.models import DatasetState, WechatMiniProgram, WechatShippingRun
    from app.wechat import router, worker
    from app.wechat.client import WechatError

    engine, config = migration_database
    command.upgrade(config, 'head')
    sessions = session_factory(engine)
    now = datetime(2026, 12, 23, 2)
    appid = 'wx1234567890abcdef'
    with sessions.begin() as db:
        db.get(DatasetState, 1).initialization_status = 'complete'
        db.add(WechatMiniProgram(appid=appid, name='演练', token_mode='secret', credential_ciphertext='fixture',
                                 is_orders_enabled=True, shipping_time=time(10), item_description='物料',
                                 schedule_updated_at=now - timedelta(days=1)))

    calls = []

    def pending():
        calls.append(1)
        if len(calls) == 1:
            raise WechatError('WECHAT_NETWORK_ERROR', '模拟网络超时')
        return []

    monkeypatch.setattr(worker, 'client_for', lambda *args: SimpleNamespace(pending_orders=pending))
    monkeypatch.setattr(router, 'utcnow', lambda: now)
    shipping = worker.ShippingWorker(sessions, None, now=lambda: now)
    shipping.run_once()
    with sessions() as db:
        run = db.get(WechatShippingRun, (appid, now.date()))
        assert run.retry_at == now + timedelta(minutes=15)
        revision = len(run.executions)

    def submit(index):
        try:
            router.retry_shipping(appid, now.date(), router.RetryShipping(revision=revision),
                                  SimpleNamespace(state=SimpleNamespace(wechat_request_id=f'test-{index}')),
                                  SimpleNamespace(open_id='fixture'), SimpleNamespace(sessions=sessions))
            return 202
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [202, 409]
        list(pool.map(lambda _: shipping.run_once(), range(2)))
    with sessions() as db:
        run = db.get(WechatShippingRun, (appid, now.date()))
        assert run.status == 'succeeded' and run.retry_at is None and len(calls) == 2


def test_wechat_notification_migration_preserves_existing_program_and_guards_config(migration_database):
    engine, config = migration_database
    previous = '0037_employee_departure'
    command.upgrade(config, previous)
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO wechat_miniprogram (appid, name, token_mode, credential_ciphertext, schedule_updated_at) "
            "VALUES ('wx1234567890abcdef', '已有小程序', 'secret', 'fixture', UTC_TIMESTAMP())"
        ))
    before = schema_snapshot(engine)
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.begin() as connection:
        row = connection.execute(text(
            "SELECT quick_threshold, real_time_threshold, quota_alerts, quota_check_at FROM wechat_miniprogram"
        )).one()
        assert tuple(row) == (None, None, None, None)
        connection.execute(text("UPDATE wechat_miniprogram SET quick_threshold=10 WHERE appid='wx1234567890abcdef'"))
    with pytest.raises(RuntimeError, match='WECHAT_NOTIFICATION_SETTINGS_IN_USE'):
        command.downgrade(config, previous)
    assert database_ready(engine)['schema'] == 'ready'
    with engine.begin() as connection:
        connection.execute(text("UPDATE wechat_miniprogram SET quick_threshold=NULL WHERE appid='wx1234567890abcdef'"))
    command.downgrade(config, previous)
    assert schema_snapshot(engine) == before


@pytest.mark.parametrize('checkpoint', ['ADD COLUMN token_digest', 'MODIFY token_digest', 'CREATE UNIQUE INDEX'])
def test_mysql_session_migration_retry_revokes_old_tokens(migration_database, checkpoint):
    from datetime import datetime

    engine, config = migration_database
    command.upgrade(config, '0007_schema_alignment')
    legacy_token = 'synthetic-legacy-cookie-for-migration'
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO admin_allowlist(open_id, created_at) VALUES ('ou_test', UTC_TIMESTAMP())"))
        connection.execute(text('''INSERT INTO admin_session(id, open_id, csrf_hash, expires_at)
            VALUES (:token, 'ou_test', 'synthetic-csrf', '2099-01-01')'''), {'token': legacy_token})
    # 在已提交 DDL 之后失败，再使用原迁移重跑，覆盖 MySQL DDL 隐式提交边界。
    def interrupt(connection, cursor, statement, parameters, context, executemany):
        if checkpoint in statement:
            raise RuntimeError('injected migration interruption')
    from sqlalchemy.engine import Engine
    event.listen(Engine, 'after_cursor_execute', interrupt)
    try:
        with pytest.raises(RuntimeError, match='injected migration interruption'):
            command.upgrade(config, 'head')
    finally:
        event.remove(Engine, 'after_cursor_execute', interrupt)
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.connect() as connection:
        rows = connection.execute(text('SELECT id, token_digest, revoked_at FROM admin_session')).all()
        assert len(rows) == 1
        assert rows[0].id != legacy_token
        assert rows[0].token_digest == hashlib.sha256(legacy_token.encode()).hexdigest()
        assert rows[0].revoked_at is not None
    repository = SqlIdentityRepository(session_factory(engine), 's' * 32)
    assert repository.authenticate_session(legacy_token, datetime.utcnow()) is None
    assert repository.authenticate_session(rows[0].token_digest, datetime.utcnow()) is None


def test_mysql_collation_conflict_stops_before_any_alignment_ddl(migration_database):
    engine, config = migration_database
    command.upgrade(config, '0006_column_comments')
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO pending_fact(object_type,source_id,normalized_data,error_code,updated_at) VALUES ('type','same','{}','test',UTC_TIMESTAMP()), ('type ','same','{}','test',UTC_TIMESTAMP())"))
    before = schema_snapshot(engine)
    with pytest.raises(RuntimeError, match='唯一键冲突'):
        command.upgrade(config, '0007_schema_alignment')
    assert schema_snapshot(engine) == before


def test_mysql_offline_new_database_matches_online_target(migration_database):
    engine, config = migration_database
    output = StringIO()
    config.output_buffer = output
    command.upgrade(config, 'head', sql=True)
    # 本项目迁移无存储过程或含分号的字面值，按语句执行生成包。
    with engine.begin() as connection:
        for statement in output.getvalue().split(';'):
            if statement.strip():
                connection.exec_driver_sql(statement, execution_options={"no_parameters": True})
    assert check_schema(engine)['errors'] == []


def test_mysql_schema_check_rejects_prefix_unique_index(migration_database):
    engine, config = migration_database
    command.upgrade(config, 'head')
    with engine.begin() as connection:
        connection.execute(text('ALTER TABLE admin_session DROP INDEX uq_admin_session_token_digest, ADD UNIQUE INDEX uq_admin_session_token_digest(token_digest(16))'))
    assert 'admin_session.index_definition.uq_admin_session_token_digest' in check_schema(engine)['errors']


def test_mcp_upgrade_from_current_main_preserves_existing_schema_and_data(migration_database):
    """真实 0008→0009 只新增回执表，保留当前会话安全与既有表元数据。"""
    engine, config = migration_database
    command.upgrade(config, '0008_session_digest')
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO admin_allowlist(open_id,created_at) VALUES ('ou_merge',UTC_TIMESTAMP())"))
        connection.execute(text("""INSERT INTO admin_session(id,token_digest,open_id,csrf_hash,expires_at)
            VALUES ('merge-internal',:digest,'ou_merge','synthetic-csrf','2099-01-01')"""),
                           {'digest': hashlib.sha256(b'synthetic-merge-cookie').hexdigest()})
    before = schema_snapshot(engine)
    with engine.connect() as connection:
        rows = connection.execute(text('SELECT * FROM admin_session')).all()
    command.upgrade(config, '0009_operation_receipt')
    after = schema_snapshot(engine)
    assert after['versions'] == ['0009_operation_receipt']
    assert set(after['tables']) == {*before['tables'], 'operation_receipt'}
    assert all(after['tables'][name] == spec for name, spec in before['tables'].items())
    with engine.connect() as connection:
        assert connection.execute(text('SELECT * FROM admin_session')).all() == rows
    # 当前 head 还增加了组织浏览字段；历史 0009 不应被当作当前完整结构。
    # 本测试的保留保证由上面的逐表快照断言覆盖。
    assert 'schema.version' in check_schema(engine)['errors']
    command.downgrade(config, '0008_session_digest')
    assert schema_snapshot(engine) == before
