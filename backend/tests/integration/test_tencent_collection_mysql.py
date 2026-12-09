"""数据采集改版，通过真实 HTTP、MySQL 和 worker 验证。"""
from datetime import datetime, timedelta

from app.config import get_settings
from app.main import app
from app.tencent import cost_router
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
    body = {'month': '2026-11', 'idempotency_key': 'check-november'}
    url = base + '/collection-reconciliations'
    first = client.post(url, json=body)
    assert first.status_code == 202, first.text
    job = first.json()['data']
    assert job['task_type'] == 'reconcile'
    assert client.post(url, json={**body, 'idempotency_key': 'second-click'}).json()['data']['id'] == job['id']
    assert worker.run_once()
    result = client.get('/admin/api/tencent/cost-jobs/' + job['id']).json()['data']
    assert client.post(url, json={**body, 'idempotency_key': 'second-click'}).json()['data']['id'] == job['id']
    assert client.post(url, json={**body, 'month':'2026-10', 'idempotency_key': 'second-click'}).status_code == 409
    assert result['reconciliation']['previous_total'] == '12.00000000'
    assert result['reconciliation']['total'] == '12.00000000'
    assert result['reconciliation']['difference'] == '0.00000000'
    snapshot = client.get(base + '/cost-dashboard?start_month=2026-11&end_month=2026-11').json()['data']
    assert snapshot['months'][0]['reconciliation_status'] == 'reconciled'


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
                                 'source': 'restored', 'trend': None, 'future': False}
    assert initial['fillable_dates'] == [f'2026-11-{day:02}' for day in range(2, 31)]
    queried.clear()
    url = base + '/collection-daily-fills'
    fill = {'month': '2026-11', 'idempotency_key': 'fill-gaps'}
    accepted = client.post(url, json=fill)
    assert accepted.status_code == 202, accepted.text
    parent_id = accepted.json()['data']['id']
    assert client.post(url, json={**fill, 'idempotency_key': 'duplicate'}).json()['data']['id'] == parent_id
    for _ in range(29):
        assert worker.run_once()
    assert queried == set(initial['fillable_dates'])
    detail = client.get('/admin/api/tencent/cost-jobs/' + parent_id).json()['data']
    assert detail['status'] == 'partial_failed'
    assert detail['missing_daily_dates'] == ['2026-11-03']
    assert client.post(url, json={**fill, 'idempotency_key': 'duplicate'}).json()['data']['id'] == parent_id
    calendar = client.get(calendar_url).json()['data']
    assert calendar['days'][1]['total'] == '12.00000000'
    assert calendar['days'][1]['source'] == 'collected'
    assert calendar['days'][2]['total'] is None
    assert calendar['differs_from_reconciled'] is True
    bill = client.get(base + '/cost-dashboard?start_month=2026-11&end_month=2026-11').json()['data']['months'][0]
    assert bill['total'] == '12.00000000'
    assert bill['reconciliation_status'] == 'reconciled'
    assert bill['status'] == 'complete'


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
