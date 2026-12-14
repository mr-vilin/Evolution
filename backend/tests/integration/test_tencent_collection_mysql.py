"""数据采集改版，通过真实 HTTP、MySQL 和 worker 验证。"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

from app.config import get_settings
from app.main import app
from app.persistence.models import TencentSyncJob
from app.tencent import cost_calendar, cost_dashboard, cost_router
from app.tencent.cost_scheduler import TencentCostScheduler
from app.tencent.cost_worker import TencentCostWorker
from test_tencent_accounts_mysql import tencent_http
from test_tencent_cost_mysql import cost_http
from test_tencent_daily_mysql import daily_transport


def test_monthly_waits_for_all_daily_attempts(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = [datetime(2026, 12, 2, 17)]
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now[0])
    settings = app.dependency_overrides[get_settings]()
    # 在固定业务时钟重新开启，验收补排当日任务与上月核对。
    path=base+'/cost-config'
    initial=client.get(path).json()['data']
    off=client.put(path,json={'revision':initial['revision'],'is_enabled':False}).json()['data']
    assert client.put(path,json={'revision':off['revision'],'is_enabled':True}).status_code==200
    config = client.get(base + '/cost-config').json()['data']
    assert config['is_enabled'] and config['reconcile_day'] == 3
    scheduler = TencentCostScheduler(sessions, settings, now=lambda: now[0])
    scheduler.tick()
    scheduler.tick()
    jobs = client.get(base + '/cost-jobs?collection=true').json()['data']
    daily, monthly = sorted(jobs, key=lambda j: j['task_type'])
    assert daily['period_key'] == '2026-12-02'
    assert monthly['period_key'] == '2026-11'
    assert monthly['display_status'] == 'waiting_daily'

    def transport(credential, action, params):
        if params.get('PeriodType') == 'day':
            return b'{"Response":{"Error":{"Code":"InternalError"},"RequestId":"day"}}'
        return daily_transport(credential, action, params)

    worker = TencentCostWorker(sessions, settings, transport, now=lambda: now[0])
    for attempt in range(3):
        assert worker.run_once()
        detail = client.get('/admin/api/tencent/cost-jobs/' + daily['id']).json()['data']
        assert len(detail['attempts']) == attempt + 1
        assert detail['attempt_count'] == attempt + 1
        assert detail['executor_name'] == '系统'
        assert detail['first_started_at'] == detail['attempts'][0]['started_at']
        assert detail['latest_started_at'] == detail['attempts'][-1]['started_at']
        listed = next(job for job in client.get(base+'/cost-jobs?collection=true').json()['data'] if job['id'] == daily['id'])
        assert listed['latest_started_at'] == detail['latest_started_at']
        assert listed['latest_attempt']['error_code'] == detail['attempts'][-1]['error_code']
        if attempt < 2:
            assert detail['status'] == 'retry_wait'
            waiting_url = base + '/cost-jobs?collection=true&status=waiting&page_size=1'
            first = client.get(waiting_url).json()
            second = client.get(waiting_url + '&page=2').json()
            assert first['meta']['total'] == second['meta']['total'] == 2
            assert {first['data'][0]['id'], second['data'][0]['id']} == {daily['id'], monthly['id']}
            assert not worker.run_once()
            now[0] += timedelta(minutes=2)
    assert detail['status'] == 'failed'
    assert worker.run_once()
    reconciliation = client.get('/admin/api/tencent/cost-jobs/' + monthly['id']).json()['data']['reconciliation']
    assert reconciliation['missing_days'] == 30
    assert reconciliation['previous_total'] is None
    assert reconciliation['difference'] is None
    assert reconciliation['adjustment_amount'] == reconciliation['total']
    view = client.get(base + '/cost-dashboard?start_month=2026-11&end_month=2026-11').json()['data']
    assert view['months'][0]['reconciliation_status'] == 'reconciled'


def test_manual_month_range_when_auto_off_is_idempotent_and_serial(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = datetime(2026, 12, 8, 4)
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now)
    config = client.get(base+'/cost-config').json()['data']
    assert client.put(base+'/cost-config', json={'revision':config['revision'],'is_enabled':False}).status_code==200
    body={'start_month':'2026-09','end_month':'2026-11','idempotency_key':'history'}
    first=client.post(base+'/collection-months',json=body)
    assert first.status_code==202,first.text
    jobs=first.json()['data']
    assert [job['month'] for job in jobs]==['2026-09','2026-10','2026-11']
    assert client.post(base+'/collection-months',json=body).json()==first.json()
    assert client.post(base+'/collection-months',json={**body,'start_month':'2026-10'}).status_code==409
    page=client.get(base+'/cost-jobs?collection=true&status=waiting_previous&page_size=1').json()
    assert page['meta']['total']==2 and page['data'][0]['month']=='2026-11'
    waiting = client.get(base + '/cost-jobs?collection=true&status=waiting').json()
    assert waiting['meta']['total'] == 3
    assert {job['id'] for job in waiting['data']} == {job['id'] for job in jobs}
    worker=TencentCostWorker(sessions,app.dependency_overrides[get_settings](),daily_transport,now=lambda:now)
    for job in jobs:
        claim=worker.claim()
        assert str(claim.job_id)==job['id']
        assert worker.execute(claim)
    assert not worker.run_once()
    view=client.get(base+'/cost-dashboard?start_month=2026-09&end_month=2026-11').json()['data']
    assert view['known_total']=='36.00000000'
    assert all(month['reconciliation_status']=='collected' for month in view['months'])


def test_manual_reconciliation_reuses_pending_task_and_publishes_month(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = datetime(2026, 12, 8, 4)
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now)
    config = client.get(base + '/cost-config').json()['data']
    assert client.put(base + '/cost-config', json={'revision': config['revision'], 'is_enabled': False}).status_code == 200
    worker = TencentCostWorker(sessions, app.dependency_overrides[get_settings](), daily_transport, now=lambda: now)
    month = {'start_month': '2026-11', 'end_month': '2026-11', 'idempotency_key': 'fetch-november'}
    assert client.post(base + '/collection-months', json=month).status_code == 202
    assert worker.run_once()
    coverage_url = base + '/cost-dashboard?start_month=2026-11&end_month=2026-11&view=coverage'
    assert client.get(coverage_url).json()['data']['months'][0]['reconciling'] is False
    body = {'month': '2026-11', 'idempotency_key': 'check-november'}
    url = base + '/collection-reconciliations'
    first = client.post(url, json=body)
    assert first.status_code == 202, first.text
    job = first.json()['data']
    assert job['task_type'] == 'reconcile'
    while_queued = client.get(coverage_url).json()['data']['months'][0]
    assert while_queued['reconciling'] is True
    assert while_queued['reconciliation_status'] == 'collected'
    assert client.post(url, json={**body, 'idempotency_key': 'second-click'}).json()['data']['id'] == job['id']
    assert worker.run_once()
    result = client.get('/admin/api/tencent/cost-jobs/' + job['id']).json()['data']
    assert client.post(url, json={**body, 'idempotency_key': 'second-click'}).json()['data']['id'] == job['id']
    assert client.post(url, json={**body, 'month':'2026-10', 'idempotency_key': 'second-click'}).status_code == 409
    assert result['reconciliation']['previous_total'] == '12.00000000'
    assert result['reconciliation']['total'] == '12.00000000'
    assert result['reconciliation']['difference'] == '0.00000000'
    completed = client.get(coverage_url).json()['data']['months'][0]
    assert completed['reconciliation_status'] == 'reconciled'
    assert completed['reconciling'] is False


def test_daily_average_excludes_previous_month_and_classifies_thresholds(cost_http, monkeypatch):
    client, _, account = cost_http
    monkeypatch.setattr(cost_router, 'utcnow', lambda: datetime(2026, 12, 8, 4))
    totals = {'2026-10-31': (Decimal('9999'), 'restored')}
    totals.update({f'2026-11-{day:02}': (Decimal(amount), 'collected')
                   for day, amount in enumerate(('0', '100', '120', '120.00000001', '159.99999999'), 1)})
    monkeypatch.setattr(cost_calendar, 'daily_totals', lambda *args: totals)
    url = f"/admin/api/tencent/accounts/{account['id']}/cost-calendar/2026-11"
    data = client.get(url).json()['data']
    assert data['daily_average'] == '100.00000000'
    assert data['reconciliation_difference'] is None
    assert [day['average_level'] for day in data['days'][:6]] == [
        'within_average', 'within_average', 'within_20_percent', 'over_20_percent', 'over_20_percent', None,
    ]
    totals.clear()
    data = client.get(url).json()['data']
    assert data['daily_average'] is None
    assert all(day['average_level'] is None for day in data['days'])


def test_unconfirmed_day_can_be_rerun_after_month_bill_and_updates_calendar(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = [datetime(2026, 12, 14, 4)]
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now[0])
    settings = app.dependency_overrides[get_settings]()

    def empty_day(credential, action, params):
        raw = daily_transport(credential, action, params)
        if params.get('PeriodType') != 'day':
            return raw
        result = json.loads(raw)
        summary = result['Response']['TotalDetail']
        summary['Total'] = summary['TimeDetail'][0]['Money'] = '-'
        result['Response'].update(Total=0, Detail=[])
        return json.dumps(result).encode()

    day = '2026-11-30'
    created = client.post(base + '/cost-jobs', json={
        'month':'2026-11', 'day':day, 'idempotency_key':'pending-day',
    })
    assert created.status_code == 202, created.text
    original_url = created.json()['data']['status_url']
    worker = TencentCostWorker(sessions, settings, empty_day, now=lambda: now[0])
    for _ in range(3):
        assert worker.run_once()
        now[0] += timedelta(minutes=2)
    original = client.get(original_url).json()['data']
    assert original['display_status'] == 'abnormal'
    assert original['error_code'] == 'TENCENT_COST_ZERO_UNCONFIRMED'
    assert [job['id'] for job in client.get(base + '/cost-jobs?status=abnormal').json()['data']] == [original['id']]
    assert client.get(base + '/cost-jobs?status=failed').json()['data'] == []

    calendar_url = base + '/cost-calendar/2026-11'
    calendar = client.get(calendar_url).json()['data']
    assert calendar['days'][-1]['pending_confirmation'] is True
    assert calendar['days'][-1]['total'] is None
    assert calendar['daily_average'] is None
    assert day in calendar['missing_dates']

    worker = TencentCostWorker(sessions, settings, daily_transport, now=lambda: now[0])
    month = client.post(base + '/cost-jobs', json={'month':'2026-11', 'idempotency_key':'complete-month'})
    assert month.status_code == 202, month.text
    assert worker.run_once()
    rerun = client.post(original_url + '/rerun', json={'idempotency_key':'refresh-day', 'reason':'refresh_result'})
    assert rerun.status_code == 202, rerun.text
    new_job = rerun.json()['data']
    assert new_job['granularity'] == 'day' and new_job['period_key'] == day
    assert new_job['source_job_id'] == original['id']
    assert worker.run_once()

    calendar = client.get(calendar_url).json()['data']
    assert 'pending_confirmation' not in calendar['days'][-1]
    assert calendar['days'][-1]['total'] == calendar['daily_average'] == '12.00000000'
    assert day not in calendar['missing_dates']
    assert client.get(new_job['status_url']).json()['data']['status'] == 'succeeded'


def test_current_month_fill_repairs_dashboard_even_when_calendar_has_old_receipt(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = datetime(2026, 12, 2, 4)
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now)
    config = client.get(base + '/cost-config').json()['data']
    assert client.put(base + '/cost-config', json={'revision': config['revision'], 'is_enabled': False}).status_code == 200
    url = base + '/collection-daily-fills'
    old_fill = client.post(url, json={'month': '2026-12', 'idempotency_key': 'old-fill'})
    assert old_fill.status_code == 202, old_fill.text
    old_batch = client.get(old_fill.json()['data']['status_url']).json()['data']
    with sessions.begin() as db:
        old_job = db.get(TencentSyncJob, int(old_batch['children'][0]['id']))
        old_parent = db.get(TencentSyncJob, int(old_batch['id']))
        # 模拟升级前已受理、仅发布日历回执的任务快照。
        old_job.snapshot = {key: value for key, value in old_job.snapshot.items() if key != 'publish_billing'}
        old_parent.snapshot = {key: value for key, value in old_parent.snapshot.items() if key != 'publish_billing'}

    fill = {'month': '2026-12', 'idempotency_key': 'repair-fill', 'confirmed_dates': ['2026-12-01'],
            'expected_publish_billing': True}
    active_legacy = client.post(url, json=fill)
    assert active_legacy.status_code == 409 and 'TENCENT_COST_DAILY_FILL_PENDING' in active_legacy.text

    worker = TencentCostWorker(sessions, app.dependency_overrides[get_settings](), daily_transport, now=lambda: now)
    assert worker.run_once()
    calendar_url = base + '/cost-calendar/2026-12'
    calendar = client.get(calendar_url).json()['data']
    assert calendar['missing_dates'] == []
    assert calendar['days'][0]['total'] == '12.00000000'
    assert calendar['fillable_dates'] == ['2026-12-01']

    stale_mode = client.post(url, json={**fill, 'expected_publish_billing': False})
    assert stale_mode.status_code == 409 and 'TENCENT_COST_DAILY_GAPS_CHANGED' in stale_mode.text
    stale = client.post(url, json={**fill, 'confirmed_dates': ['2026-12-02']})
    assert stale.status_code == 409 and 'TENCENT_COST_DAILY_GAPS_CHANGED' in stale.text
    accepted = client.post(url, json=fill)
    assert accepted.status_code == 202, accepted.text
    duplicate = client.post(url, json={**fill, 'idempotency_key': 'another-click'})
    assert duplicate.json()['data']['id'] == accepted.json()['data']['id']
    now += timedelta(days=1)
    expanded = client.post(url, json={**fill, 'idempotency_key': 'after-midnight',
                                    'confirmed_dates': ['2026-12-01', '2026-12-02']})
    assert expanded.status_code == 409 and 'TENCENT_COST_DAILY_FILL_PENDING' in expanded.text
    now -= timedelta(days=1)
    assert worker.run_once()
    batch = client.get(accepted.json()['data']['status_url']).json()['data']
    assert batch['status'] == 'succeeded'
    assert batch['missing_daily_dates'] == []

    class DashboardClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.replace(tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(cost_dashboard, 'datetime', DashboardClock)
    query = '?start_month=2026-12&end_month=2026-12'
    dashboard = client.get(base + '/cost-dashboard' + query + '&view=overview').json()['data']
    assert dashboard['months'][0]['covered_dates'] == ['2026-12-01']
    assert dashboard['months'][0]['missing_dates'] == []
    assert dashboard['metrics']['current_month']['total'] == '12.00000000'
    assert dashboard['metrics']['current_month']['missing_days'] == 0
    assert {product['source_name']: product['amounts']['2026-12'] for product in dashboard['products']} == {
        '样例产品甲': '12.34567890', '样例产品乙': '-0.34567890',
    }
    exported = client.get(base + '/cost-export' + query)
    assert exported.status_code == 200
    assert '样例产品甲,p_synthetic_a,已映射,12.34567890' in exported.text
    assert client.get(calendar_url).json()['data']['fillable_dates'] == []


def test_current_month_partial_fill_can_retry_only_missing_billing_days(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = datetime(2026, 12, 3, 4)
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now)
    config = client.get(base + '/cost-config').json()['data']
    assert client.put(base + '/cost-config', json={'revision': config['revision'], 'is_enabled': False}).status_code == 200

    def unavailable_day(credential, action, params):
        if params.get('BeginTime', '').startswith('2026-12-02'):
            return b'{"Response":{"Error":{"Code":"InvalidParameter"},"RequestId":"unavailable-date"}}'
        return daily_transport(credential, action, params)

    url = base + '/collection-daily-fills'
    body = {'month': '2026-12', 'idempotency_key': 'partial-billing-fill'}
    accepted = client.post(url, json=body)
    assert accepted.status_code == 202, accepted.text
    settings = app.dependency_overrides[get_settings]()
    worker = TencentCostWorker(sessions, settings, unavailable_day, now=lambda: now)
    assert worker.run_once()
    assert worker.run_once()
    batch = client.get(accepted.headers['location']).json()['data']
    assert batch['status'] == 'partial_failed'
    assert batch['missing_daily_dates'] == ['2026-12-02']

    calendar_url = base + '/cost-calendar/2026-12'
    calendar = client.get(calendar_url).json()['data']
    assert calendar['fillable_dates'] == ['2026-12-02']
    retry = client.post(url, json={**body, 'idempotency_key': 'retry-billing-fill'})
    assert retry.status_code == 202, retry.text
    worker = TencentCostWorker(sessions, settings, daily_transport, now=lambda: now)
    assert worker.run_once()
    retry_batch = client.get(retry.headers['location']).json()['data']
    assert [child['period_key'] for child in retry_batch['children']] == ['2026-12-02']
    period = client.get(base + '/cost-periods/2026-12').json()['data']
    assert period['total'] == '24.00000000'
    assert period['covered_dates'] == ['2026-12-01', '2026-12-02']


def test_daily_calendar_restores_original_total_and_fills_gaps_without_changing_month(cost_http, monkeypatch):
    client, sessions, account = cost_http
    base = f"/admin/api/tencent/accounts/{account['id']}"
    now = datetime(2026, 12, 8, 4)
    monkeypatch.setattr(cost_router, 'utcnow', lambda: now)
    config = client.get(base + '/cost-config').json()['data']
    assert client.put(base + '/cost-config', json={'revision': config['revision'], 'is_enabled': False}).status_code == 200
    queried = set()

    def transport(credential, action, params):
        if params.get('PeriodType') == 'day':
            day = params['BeginTime'][:10]
            queried.add(day)
            if day == '2026-11-03':
                return b'{"Response":{"Error":{"Code":"InvalidParameter"},"RequestId":"unavailable-date"}}'
        return daily_transport(credential, action, params)

    worker = TencentCostWorker(sessions, app.dependency_overrides[get_settings](), transport, now=lambda: now)
    original = {'month': '2026-11', 'day': '2026-11-01', 'idempotency_key': 'original-day'}
    assert client.post(base + '/cost-jobs', json=original).status_code == 202
    assert worker.run_once()
    month = {'start_month': '2026-11', 'end_month': '2026-11', 'idempotency_key': 'whole-month'}
    assert client.post(base + '/collection-months', json=month).status_code == 202
    assert worker.run_once()
    assert client.post(base + '/collection-reconciliations',
                       json={'month': '2026-11', 'idempotency_key': 'check-month'}).status_code == 202
    assert worker.run_once()
    calendar_url = base + '/cost-calendar/2026-11'
    initial = client.get(calendar_url).json()['data']
    assert initial['days'][0] == {'date': '2026-11-01', 'total': '12.00000000',
                                 'source': 'restored', 'trend': None, 'average_level': 'within_average', 'future': False}
    assert initial['daily_average'] == '12.00000000'
    assert initial['reconciliation_difference'] == '0.00000000'
    assert initial['fillable_dates'] == [f'2026-11-{day:02}' for day in range(2, 31)]
    queried.clear()
    url = base + '/collection-daily-fills'
    fill = {'month': '2026-11', 'idempotency_key': 'fill-gaps'}
    accepted = client.post(url, json=fill)
    assert accepted.status_code == 202, accepted.text
    parent_id = accepted.json()['data']['id']
    assert client.post(url, json={**fill, 'idempotency_key': 'duplicate'}).json()['data']['id'] == parent_id
    detail_url = '/admin/api/tencent/cost-jobs/' + parent_id
    queued = client.get(detail_url).json()['data']
    assert queued['attempt_count'] == 0
    assert queued['first_started_at'] is None and queued['batch_started_at'] is None
    assert all(child['attempt_count'] == 0 and child['latest_attempt'] is None for child in queued['children'])
    with sessions.begin() as db:
        # 复现队列中的日账补采开始执行前，整月账单已经提交。
        billing_child = db.get(TencentSyncJob, int(queued['children'][0]['id']))
        billing_child.snapshot = {**billing_child.snapshot, 'publish_billing': True}
    for _ in range(29):
        assert worker.run_once()
    assert queried == set(initial['fillable_dates'])
    detail = client.get(detail_url).json()['data']
    first_start = now.replace(tzinfo=timezone.utc)
    assert detail['attempt_count'] == 29
    assert datetime.fromisoformat(detail['first_started_at']) == first_start
    assert datetime.fromisoformat(detail['batch_started_at']) == first_start
    assert detail['status'] == 'partial_failed'
    assert detail['missing_daily_dates'] == ['2026-11-03']
    history = {child['period_key']: child for child in detail['children']}
    assert len(detail['children']) == len(history) == 29
    success = history['2026-11-02']
    assert success['attempt_count'] == 1
    assert datetime.fromisoformat(success['latest_started_at']) == now.replace(tzinfo=timezone.utc)
    assert success['latest_attempt']['execution_output']['total'] == '12.00000000'
    assert history['2026-11-03']['latest_attempt']['status'] == 'failed'
    assert client.post(url, json={**fill, 'idempotency_key': 'duplicate'}).json()['data']['id'] == parent_id
    calendar = client.get(calendar_url).json()['data']
    assert calendar['days'][1]['total'] == '12.00000000'
    assert calendar['days'][1]['source'] == 'collected'
    assert calendar['days'][2]['total'] is None
    assert calendar['days'][2]['average_level'] is None
    assert calendar['differs_from_reconciled'] is True
    assert calendar['daily_average'] == '12.00000000'
    assert calendar['reconciliation_difference'] == '336.00000000'
    bill = client.get(base + '/cost-dashboard?start_month=2026-11&end_month=2026-11').json()['data']['months'][0]
    assert bill['total'] == '12.00000000'
    assert bill['reconciliation_status'] == 'reconciled'
    assert bill['status'] == 'complete'

    # 下一批仅剩一个日期，该日期暂时失败后重试，两次均应计入本批次数。
    next_day_calls = 0

    def retry_transport(credential, action, params):
        nonlocal next_day_calls
        next_day_calls += 1
        if next_day_calls == 1:
            return b'{"Response":{"Error":{"Code":"InternalError"},"RequestId":"retryable-date"}}'
        return daily_transport(credential, action, params)

    now += timedelta(minutes=5)
    next_start = now.replace(tzinfo=timezone.utc)
    accepted = client.post(url, json={**fill, 'idempotency_key': 'fill-again'})
    assert accepted.status_code == 202, accepted.text
    next_parent_id = accepted.json()['data']['id']
    next_detail_url = '/admin/api/tencent/cost-jobs/' + next_parent_id
    queued = client.get(next_detail_url).json()['data']
    assert queued['attempt_count'] == 0 and queued['batch_started_at'] is None
    assert datetime.fromisoformat(queued['first_started_at']) == first_start
    retry_worker = TencentCostWorker(sessions, app.dependency_overrides[get_settings](), retry_transport, now=lambda: now)
    assert retry_worker.run_once()
    waiting = client.get(next_detail_url).json()['data']
    assert waiting['attempt_count'] == 1
    assert waiting['children'][0]['status'] == 'retry_wait'
    now = datetime.fromisoformat(waiting['children'][0]['next_attempt_at']).replace(tzinfo=None)
    assert retry_worker.run_once()
    retried = client.get(next_detail_url).json()['data']
    assert retried['status'] == 'succeeded'
    assert retried['attempt_count'] == retried['children'][0]['attempt_count'] == 2
    assert datetime.fromisoformat(retried['first_started_at']) == first_start
    assert datetime.fromisoformat(retried['batch_started_at']) == next_start
    listed = client.get(base + '/cost-jobs?collection=true&task_type=daily_fill').json()['data']
    assert listed[0]['id'] == next_parent_id
    assert listed[0]['batch_started_at'] == retried['batch_started_at']


def test_changing_reconciliation_date_during_outage_uses_new_date(cost_http,monkeypatch):
    client,sessions,account=cost_http
    base=f"/admin/api/tencent/accounts/{account['id']}"
    now=[datetime(2026,12,1,17)]
    monkeypatch.setattr(cost_router,'utcnow',lambda:now[0])
    path=base+'/cost-config'
    off=client.put(path,json={'revision':0,'is_enabled':False}).json()['data']
    on=client.put(path,json={'revision':off['revision'],'is_enabled':True}).json()['data']
    assert client.put(path,json={'revision':on['revision'],'is_enabled':True,'reconcile_day':2}).status_code==422
    now[0]=datetime(2026,12,8,4)
    updated=client.put(path,json={'revision':on['revision'],'is_enabled':True,'reconcile_day':10})
    assert updated.status_code==200,updated.text
    assert not client.get(base+'/cost-jobs?task_type=monthly').json()['data']
    assert len(client.get(base+'/cost-jobs?task_type=daily').json()['data'])==7
    now[0]=datetime(2026,12,9,17)
    scheduler=TencentCostScheduler(sessions,app.dependency_overrides[get_settings](),now=lambda:now[0])
    scheduler.tick(); scheduler.tick()
    monthly,=client.get(base+'/cost-jobs?task_type=monthly').json()['data']
    assert monthly['scheduled_at']=='2026-12-09T17:00:00Z'
    assert monthly['display_status']=='waiting_daily'


def test_daily_running_during_disable_and_enable_can_finish_and_release_monthly(cost_http,monkeypatch):
    client,sessions,account=cost_http
    base=f"/admin/api/tencent/accounts/{account['id']}"
    now=datetime(2026,12,3,5)
    monkeypatch.setattr(cost_router,'utcnow',lambda:now)
    path=base+'/cost-config'
    off=client.put(path,json={'revision':0,'is_enabled':False}).json()['data']
    on=client.put(path,json={'revision':off['revision'],'is_enabled':True}).json()['data']
    failed=[False]

    def transport(credential,action,params):
        if params.get('PeriodType')=='day' and not failed[0]:
            failed[0]=True
            return b'{"Response":{"Error":{"Code":"InternalError"},"RequestId":"disabled-attempt"}}'
        return daily_transport(credential,action,params)

    worker=TencentCostWorker(sessions,app.dependency_overrides[get_settings](),transport,now=lambda:now)
    claim=worker.claim()
    off=client.put(path,json={'revision':on['revision'],'is_enabled':False}).json()['data']
    assert client.get(base+'/cost-jobs?task_type=monthly').json()['data'][0]['status']=='stopped'
    assert client.put(path,json={'revision':off['revision'],'is_enabled':True}).status_code==200
    assert worker.execute(claim) is None
    assert worker.run_once()
    daily,=client.get(base+'/cost-jobs?task_type=daily').json()['data']
    assert daily['status']=='succeeded'
    assert worker.run_once()
    monthly,=client.get(base+'/cost-jobs?task_type=monthly').json()['data']
    assert monthly['status']=='succeeded'
