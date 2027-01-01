"""仅在明确提供独立 MySQL _test URL 时执行；不使用 SQLite 替代。"""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.evaluation.cases import load_case
from app.evaluation.fixtures import evaluation_database, reset_test_database, seed_case, verify_test_database, FAKE_APP_ID, FAKE_TENANT_KEY
from app.persistence import models as m
from app.persistence.database import create_mysql_engine
from app.persistence.database import CURRENT_SCHEMA_HEAD


CASES = Path(__file__).parents[1] / 'evaluation' / 'cases'


def assert_reset_baseline(factory):
    with factory() as db:
        assert db.get(m.DatasetState, 1).dataset_epoch == 'pending'
        assert db.get(m.DatasetState, 1).data_version == 0
        assert db.get(m.DatasetState, 1).initialization_status == 'pending'
        assert db.get(m.WorkerLease, 1).owner is None
        assert db.get(m.WorkerLease, 1).generation == 0
        assert db.get(m.SystemSetting, 'task_queue_lock').value == '1'
        assert json.loads(db.get(m.SystemSetting, 'reconcile_schedule').value)['enabled'] is False
        connection = db.get(m.FeishuConnection, 1)
        assert (connection.app_id, connection.tenant_key) == (FAKE_APP_ID, FAKE_TENANT_KEY)
        counts = {table.name: db.scalar(select(func.count()).select_from(table)) for table in m.Base.metadata.tables.values()}
        assert {key: value for key, value in counts.items() if value} == {
            'org_dataset_state': 1, 'system_setting': 2, 'org_worker_lease': 1, 'feishu_connection': 1}
        assert db.scalar(text('SELECT version_num FROM alembic_version')) == CURRENT_SCHEMA_HEAD


@pytest.mark.parametrize('case_id', ['ORG_AGENT_READ_PRIMARY_STORE', 'ORG_AGENT_READ_NOT_IN_STORE'])
def test_literal_fixture_seed_read_cleanup_repeat(evaluation_mysql_database, case_id):
    factory = evaluation_mysql_database
    case = load_case(CASES / (case_id + '.yaml'))
    original = deepcopy(case.fixture)
    for _ in range(2):
        seed_case(factory, case)
        with factory() as db:
            actual = verify_test_database(db.connection())
            assert actual['mysql_version'].startswith('8.4.')
            for section, model in [('departments', m.Department), ('employees', m.Employee),
                                   ('employee_departments', m.EmployeeDepartment), ('store_profiles', m.StoreProfile),
                                   ('employee_stores', m.EmployeeStore), ('system_settings', m.SystemSetting)]:
                for literal in case.fixture[section]:
                    identity = tuple(literal['key' if model is m.SystemSetting else column.key] for column in model.__mapper__.primary_key)
                    actual_row = db.get(model, identity)
                    assert actual_row is not None
                    assert {key: getattr(actual_row, "setting_key" if model is m.SystemSetting and key == "key" else key) for key in literal} == literal
            employee = db.get(m.Employee, case.expected_state['employee_id'])
            assert employee.primary_department_id == case.expected_state['primary_department_id']
            assert employee.primary_store_status == case.expected_state['primary_store_status']
            stores = db.scalars(select(m.EmployeeStore).where(m.EmployeeStore.employee_id == employee.id)).all()
            assert {row.store_id for row in stores} == set(case.expected_state['store_ids'])
            assert next((row.store_id for row in stores if row.is_primary), None) == case.expected_state['primary_store_id']
            assert [{'employee_id': row.employee_id, 'store_id': row.store_id, 'is_primary': row.is_primary, 'path': row.path}
                    for row in sorted(stores, key=lambda row: row.store_id)] == sorted(case.fixture['employee_stores'], key=lambda row: row['store_id'])
            assert db.get(m.DatasetState, 1).dataset_epoch == case.fixture['dataset_state']['dataset_epoch']
            assert db.get(m.DatasetState, 1).data_version == 1
            relations = db.scalars(select(m.EmployeeDepartment)).all()
            assert len(relations) == 2 and sum(row.is_primary for row in relations) == 1
        assert case.fixture == original
        reset_test_database(str(factory.kw['bind'].url.render_as_string(hide_password=False)))
        assert_reset_baseline(factory)


def test_seed_failure_rolls_back_all_facts_and_keeps_schedule_disabled(evaluation_mysql_database):
    factory = evaluation_mysql_database
    case = load_case(CASES / 'ORG_AGENT_READ_PRIMARY_STORE.yaml')
    case.fixture['departments'][1]['parent_id'] = 'missing-parent'
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        seed_case(factory, case)
    assert_reset_baseline(factory)


def test_reset_refuses_owned_lease_without_deleting_facts(evaluation_mysql_database):
    factory = evaluation_mysql_database
    seed_case(factory, load_case(CASES / 'ORG_AGENT_READ_PRIMARY_STORE.yaml'))
    url = factory.kw['bind'].url.render_as_string(hide_password=False)
    try:
        with factory.begin() as db:
            db.get(m.WorkerLease, 1).owner = 'test-synthetic-worker'
        with pytest.raises(RuntimeError, match='EVALUATION_WORKER_NOT_QUIET'):
            reset_test_database(url)
        with factory() as db:
            assert db.get(m.Employee, 'eval_employee_primary') is not None
    finally:
        with factory.begin() as db:
            db.get(m.WorkerLease, 1).owner = None


def test_preflight_checks_actual_session_not_only_configuration(evaluation_mysql_database):
    with evaluation_mysql_database() as db:
        db.execute(text('SET NAMES latin1'))
        try:
            with pytest.raises(ValueError, match='EVALUATION_MYSQL_CHARSET_MISMATCH'):
                verify_test_database(db.connection())
        finally:
            db.execute(text('SET NAMES utf8mb4 COLLATE utf8mb4_general_ci'))


def test_context_cleans_seeded_facts_on_exception_and_rejects_parallel_owner():
    url = os.environ.get('TEST_DATABASE_URL')
    if not url:
        pytest.skip('未提供 TEST_DATABASE_URL；Evaluation 真实 MySQL 验收尚未执行')
    case = load_case(CASES / 'ORG_AGENT_READ_NOT_IN_STORE.yaml')
    with pytest.raises(RuntimeError, match='synthetic-case-failure'):
        with evaluation_database(url) as factory:
            seed_case(factory, case)
            with pytest.raises(RuntimeError, match='EVALUATION_DATABASE_BUSY'):
                with evaluation_database(url):
                    pytest.fail('并发生命周期不应进入')
            raise RuntimeError('synthetic-case-failure')
    engine = create_mysql_engine(url)
    try:
        from app.persistence.database import session_factory
        assert_reset_baseline(session_factory(engine))
    finally:
        engine.dispose()


def test_reset_clears_all_runtime_audit_identity_and_self_referencing_rows(evaluation_mysql_database):
    from datetime import datetime

    factory = evaluation_mysql_database
    seed_case(factory, load_case(CASES / 'ORG_AGENT_READ_PRIMARY_STORE.yaml'))
    now = datetime(2026, 10, 15)
    with factory.begin() as db:
        db.add(m.JdAuthorization(scope='jd-scope', appkey='test-app', vender_id='1', created_ms=1, expires_ms=2, ciphertext='fixture'))
        db.add(m.JdPushBody(request_id='test-push', received_ms=1, raw_body=b'synthetic'))
        db.add(m.JdPushRecord(request_id='test-push', received_ms=1, result='failed'))
        db.add(m.TenantToken(scope='test-scope', expires_at=0))
        db.add(m.SyncJob(id='test-job', type='reconcile', requested_by='eval', status='failed', create_time=now, update_time=now))
        db.flush()
        db.add_all([
            m.SvgSender(name='合成发送方', secret_hash='0' * 64),
            m.SvgPrompt(text='合成检测标准', actor='eval'),
            m.SvgInspection(public_id='0' * 32, sender_id=1, idempotency_hash='1' * 64,
                            fingerprint='2' * 64, file_name='test.svg', object_prefix='fixture/',
                            sent_at=now, received_at=now, model='fixture', status='pass'),
            m.SvgApiCall(request_id='1' * 32, operation='fixture', method='POST', route='fixture',
                         started_at=now, finished_at=now, duration_ms=0),
            m.EmployeeDepartureSnapshot(
                employee_id='eval_employee_primary', publication_id='test-publication',
                detected_at=now, source='publication', job_id='test-job',
                departments=[], job_title='合成职务', profile={},
            ),
            m.SyncJobDetail(job_id='test-job', object_type='employee', object_id='eval_employee_primary', status='failed'),
            m.SyncStaging(job_id='test-job', object_type='employee', source_id='eval_employee_primary', normalized_data={}),
            m.ChangeLog(object_type='employee', object_id='eval_employee_primary', source='eval', job_id='test-job', committed_at=now),
            m.EventInbox(event_id='test-event', event_type='contact.user.updated_v3', object_id='eval_employee_primary', payload={}, status='failed', received_at=now),
            m.PendingFact(object_type='employee', source_id='eval_employee_primary', normalized_data={}, error_code='FEISHU_UNAVAILABLE', updated_at=now),
            m.StoreCodeReservation(store_code='EVAL_RESERVED', department_id='store_people', reserved_at=now),
            m.OperationReceipt(operation_id='test-operation', idempotency_key='test-key', capability='reconcile', actor_type='ci', actor_id='eval', environment='test', run_id='test-run', case_id='ORG_AGENT_READ_PRIMARY_STORE', request_hash='0' * 64, status='failed', before_epoch='test-baseline', before_version=1, created_at=now, updated_at=now),
            m.OAuthState(digest='0' * 64, expires_at=now),
            m.LoginIdentity(open_id='test-open', user_id='test-user', tenant_key='eval-fake-tenant'),
            m.AdminAllowlist(open_id='test-open', created_at=now),
            m.AdminSession(id='test-session', token_digest='f' * 64, open_id='test-open', csrf_hash='0' * 64, expires_at=now),
            m.ApiClient(id='test-client', name='合成客户端', secret_hash='0' * 64, created_at=now),
        ])
        # 全表清理用终态合成财务数据；不是业务初始化清理边界。
        account=m.TencentAccount(uin='100000001',alias='清理测试账号',credential_ref='synthetic-reset',
            revision=1,credential_revision=1,is_enabled=False,verification_status='verified',verified_at=now)
        db.add(account);db.flush()
        config=m.TencentSyncConfig(account_id=account.id,business='cost',is_enabled=False,frequency='manual',currency='CNY')
        db.add(config);db.flush()
        job=m.TencentSyncJob(config_id=config.id,account_id=account.id,dataset_epoch='test-baseline',
            idempotency_key='reset-cost',kind='period',month='2026-09',status='succeeded',snapshot={},request_id='reset-request',finished_at=now)
        db.add(job);db.flush()
        attempt=m.TencentSyncAttempt(job_id=job.id,attempt_no=1,generation=1,owner='synthetic-ended',
            status='succeeded',execution_input={},execution_output={},return_state='VALUE',started_at=now,finished_at=now)
        db.add(attempt);db.flush()
        period=m.TencentCostPeriod(account_id=account.id,month='2026-09',period_key='2026-09',granularity='month',
            currency='CNY',total='12.00000000',coverage={'status':'complete'},latest_job_id=job.id,latest_attempt_id=attempt.id)
        db.add(period);db.flush()
        db.add(m.TencentCostItem(period_id=period.id,row_no=1,source_name='合成产品',business_code='synthetic',mapping_status='mapped',amount='12.00000000'))
        db.add(m.TencentApiCall(id='reset-api-call',request_id='reset-request',direction='outbound',action='synthetic',
            method='SDK',route='synthetic',outcome='succeeded',started_at=now,returned_at=now,finished_at=now,duration_ms=0))
        appid = 'wx1234567890abcdef'
        db.add(m.WechatMiniProgram(appid=appid, name='清理测试小程序', token_mode='secret',
            credential_ciphertext='synthetic', is_orders_enabled=False, schedule_updated_at=now))
        db.flush()
        db.add(m.WechatShippingRun(appid=appid, business_date=now.date(), started_at=now, finished_at=now,
            status='succeeded', inputs={}, processed=1, succeeded=1, failed=0, unconfirmed=0))
        db.flush()
        db.add(m.WechatShippingAttempt(appid=appid, business_date=now.date(), transaction_id='fixture-order', status='succeeded'))
        db.add(m.WechatApiCall(id='wechat-reset-api', request_id='wechat-reset-request', appid=appid,
            actor_id='eval', action='wechat_app_list', method='GET', route='/admin/api/wechat/miniprograms',
            status_code=200, outcome='responded', started_at=now, finished_at=now))
        db.get(m.WorkerLease, 1).generation = 99
    with factory() as db:
        empty_tables = [
            table.name for table in m.Base.metadata.tables.values()
            if db.scalar(select(func.count()).select_from(table)) == 0
        ]
        assert not empty_tables, f'清理前缺少测试数据的表：{empty_tables}'
    reset_test_database(factory.kw['bind'].url.render_as_string(hide_password=False))
    assert_reset_baseline(factory)


@pytest.mark.parametrize('change,error', [('enabled', 'EVALUATION_SCHEDULE_MUST_BE_DISABLED'), ('duplicate', 'EVALUATION_FIXTURE_SETTINGS_DUPLICATE')])
def test_seed_rejects_unsafe_schedule_before_writing(evaluation_mysql_database, change, error):
    factory = evaluation_mysql_database
    case = load_case(CASES / 'ORG_AGENT_READ_PRIMARY_STORE.yaml')
    if change == 'enabled':
        value = json.loads(case.fixture['system_settings'][0]['value'])
        value['enabled'] = True
        case.fixture['system_settings'][0]['value'] = json.dumps(value)
    else:
        case.fixture['system_settings'].append(deepcopy(case.fixture['system_settings'][0]))
    with pytest.raises(ValueError, match=error):
        seed_case(factory, case)
    assert_reset_baseline(factory)
