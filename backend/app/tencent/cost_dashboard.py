"""当前费用的一致读取；查询和导出共享口径，不产生第二份费用。"""
from datetime import datetime, timezone, timedelta
import csv
import io
from decimal import ROUND_DOWN, Decimal, localcontext
from typing import Annotated, Literal
from calendar import monthrange
from types import SimpleNamespace
from collections import defaultdict
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from app.dependencies import get_runtime
from app.persistence.models import TencentAccount, TencentCostItem, TencentCostPeriod, TencentSyncJob, TencentSyncConfig
from app.web import utc_datetime
from .access import require_action, require_actor, require_dataset
from .collection import ACTIVE, RECONCILIATION_TASK_TYPES
from .errors import TencentError

router = APIRouter(prefix='/admin/api/tencent', tags=['腾讯云费用看板'])

STATUS_LABELS = {'complete': '完整月已覆盖', 'missing': '未同步 / 缺口', 'not_due': '未到同步日',
    'incomplete': '累计未完整', 'failed_retained': '采集失败，保留上次完整费用',
    'refreshing_retained': '更新中，保留上次完整费用', 'failed': '采集失败 / 缺口', 'pending': '等待采集'}


class DashboardQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start_month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    end_month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    currency: str = Field(default='CNY', pattern=r'^[A-Z]{3}$')


class DashboardViewQuery(DashboardQuery):
    view: Literal['details', 'overview', 'coverage'] = Field(
        default='details', description='兼容明细、费用概览（含指标）、仅账月覆盖')


def shifted_month(month, delta):
    year, number = map(int, month.split('-'))
    offset = year * 12 + number - 1 + delta
    return f'{offset // 12:04d}-{offset % 12 + 1:02d}'


def month_list(start, end):
    result = []
    while start <= end:
        result.append(start)
        start = shifted_month(start, 1)
    return result


def money(value):
    return format(value, '.8f')


def percentage(value, baseline, reason=None):
    if reason or value is None or baseline is None:
        return {'value': None, 'reason': reason or 'incomplete_coverage'}
    if baseline == 0:
        return {'value': None, 'reason': 'zero_denominator'}
    change = (Decimal(value) - Decimal(baseline)) / abs(Decimal(baseline)) * 100
    return {'value': format(change, '.6f'), 'reason': None}


def dashboard_metrics(current, periods, product_amounts, last_month_product_names,
                      unidentified_months, complete, compare_reason):
    this_month = current.strftime('%Y-%m')
    last_month = shifted_month(this_month, -1)
    year_months = month_list(current.strftime('%Y-01'), this_month)

    def total(month, *, complete_only=False):
        period = periods.get(month)
        if period and (not complete_only or complete(period)):
            return period.total
        return None

    def monthly_bill_total(month):
        period = periods.get(month)
        if period and period.granularity == 'month':
            return total(month, complete_only=True)
        return None

    def daily_average(month):
        value = monthly_bill_total(month)
        if value is None:
            return None
        year, number = map(int, month.split('-'))
        return value / monthrange(year, number)[1]

    def product_count(month):
        if monthly_bill_total(month) is None:
            return None
        return sum(value != 0 for value in product_amounts.get(month, {}).values())

    def compare(month, offset, metric):
        target = shifted_month(month, offset)
        return percentage(metric(month), metric(target), compare_reason(month, target))

    def display(value):
        return money(value) if value is not None else None

    def display_average(value):
        return display(value.quantize(Decimal('.00000001'), rounding=ROUND_DOWN)) if value is not None else None

    annual_values = [value for month in year_months if (value := total(month)) is not None]
    complete_months = [value for month in year_months[:-1]
        if (value := total(month, complete_only=True)) is not None]
    elapsed_months = year_months[:-1]
    compared_months = [shifted_month(month, -12) for month in elapsed_months]
    year_reason = next((reason for month, target in zip(elapsed_months, compared_months)
        if (reason := compare_reason(month, target))), None)
    annual_change = percentage(
        sum(complete_months),
        sum(total(month, complete_only=True) for month in compared_months) if elapsed_months and not year_reason else None,
        year_reason,
    )

    current_period = periods.get(this_month)
    current_total = total(this_month)
    covered_dates = getattr(current_period, 'covered_dates', [])
    covered_days = len(covered_dates)
    missing_days = current.day - 1 - sum(day < current.date().isoformat() for day in covered_dates)
    current_average = current_total / covered_days if covered_days else None
    last_total = monthly_bill_total(last_month)
    top_products = []
    if last_total is not None:
        nonzero = ((code, amount) for code, amount in product_amounts.get(last_month, {}).items() if amount)
        ranked = sorted(nonzero, key=lambda item: (-item[1], item[0]))
        top_products = [
            {'name': last_month_product_names[code],
             'share': format(amount / abs(last_total) * 100, '.6f') if last_total else None}
            for code, amount in ranked[:3]
        ]
    return {
        'year': {'total': display(sum(annual_values)) if annual_values else None,
            'monthly_average': display_average(sum(complete_months) / len(complete_months)) if complete_months else None,
            'yoy': annual_change},
        'last_month': {'total': display(last_total),
            'daily_average': display_average(daily_average(last_month)),
            'mom': compare(last_month, -1, monthly_bill_total), 'yoy': compare(last_month, -12, monthly_bill_total),
            'daily_average_mom': compare(last_month, -1, daily_average)},
        'current_month': {'total': display(current_total), 'daily_average': display_average(current_average),
            'covered_through': getattr(current_period, 'covered_through', None),
            'covered_days': covered_days, 'missing_days': missing_days,
            'daily_average_mom': percentage(current_average, daily_average(last_month),
                compare_reason(this_month, last_month, allow_current_partial=True))},
        'product_count': {'count': product_count(last_month),
            'has_unidentified': last_month in unidentified_months,
            'top_products': top_products,
            'mom': compare(last_month, -1, product_count), 'yoy': compare(last_month, -12, product_count)},
    }


def read_dashboard(db, account_id, params, *, now=None, view='details', dataset_epoch=None):
    """读取已提交财务当前值；组织世代只约束在途资格，不使成功账期失效。"""
    instant=now or datetime.now(timezone.utc)
    current = (instant.replace(tzinfo=timezone.utc) if instant.tzinfo is None else instant).astimezone(ZoneInfo('Asia/Shanghai'))
    this_month = current.strftime('%Y-%m')
    if not '1970-01' <= params.start_month <= params.end_month <= this_month:
        raise TencentError('TENCENT_COST_RANGE_INVALID', '请选择1970年起且不晚于当前月的有效月份范围', 422)
    if len(month_list(params.start_month, params.end_month)) > 120:
        raise TencentError('TENCENT_COST_RANGE_TOO_LARGE', '每次查询或导出最多120个月，请分段选择', 422)
    account = db.get(TencentAccount, account_id)
    if account is None:
        raise TencentError('TENCENT_ACCOUNT_NOT_FOUND', '腾讯云账号不存在', 404)
    extra = {}
    if view == 'coverage':
        extra['available_months'] = db.scalars(select(TencentCostPeriod.month).where(
            TencentCostPeriod.account_id == account_id,
            TencentCostPeriod.currency == params.currency,
            TencentCostPeriod.month.between('1970-01', this_month),
        ).distinct().order_by(TencentCostPeriod.month)).all()
    selected_months = month_list(params.start_month, params.end_month)
    # 所选区间及当前指标的对照期共用同一一致读，避免跨请求拼接费用快照。
    spans = [(shifted_month(params.start_month, -12), params.end_month)]
    if view == 'overview':
        first_metric_month = min(f'{current.year - 1}-01', shifted_month(this_month, -13))
        spans.append((first_metric_month, this_month))

    def lookup_month(column):
        return or_(*(column.between(start, end) for start, end in spans))

    periods = db.scalars(select(TencentCostPeriod).where(
        TencentCostPeriod.account_id == account_id,
        TencentCostPeriod.currency == params.currency,
        lookup_month(TencentCostPeriod.month),
    ).order_by(TencentCostPeriod.month, TencentCostPeriod.id)).all()
    # 原始日/月记录唯一保存；月总计只在当前一致读内聚合。
    by_month=defaultdict(list)
    for row in periods:by_month[row.month].append(row)
    period_by_month={}
    items = []
    if view != 'coverage':
        item_months = lookup_month(TencentCostPeriod.month) if view == 'overview' else (
            TencentCostPeriod.month.between(params.start_month, params.end_month))
        items = db.scalars(select(TencentCostItem).join(TencentCostPeriod,
            TencentCostPeriod.id == TencentCostItem.period_id).where(
            TencentCostPeriod.account_id == account_id,
            TencentCostPeriod.currency == params.currency,
            item_months,
        ).order_by(TencentCostPeriod.month, TencentCostItem.row_no)).all()
    # 最新受理/执行状态不从last_success_month推导，不把局部成功当连续覆盖。
    config = db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id == account_id,
        TencentSyncConfig.business == 'cost'))
    config_id = config.id if config else None
    jobs = db.scalars(select(TencentSyncJob).where(TencentSyncJob.config_id == config_id,
        TencentSyncJob.kind=='period', lookup_month(TencentSyncJob.month),
        or_(TencentSyncJob.task_type.is_(None), TencentSyncJob.task_type != 'daily_fill'),
        TencentSyncJob.snapshot['currency'].as_string()==params.currency)
        .order_by(TencentSyncJob.id)).all()
    latest_display={row.month:row for row in jobs}
    reconciling_months = {
        job.month for job in jobs
        if job.dataset_epoch == dataset_epoch and job.status in ACTIVE
        and (job.task_type in RECONCILIATION_TASK_TYPES or job.snapshot.get('retries_reconciliation') is True)
    } if view == 'coverage' else set()
    # 资格栅栏只隔离新执行，任务/尝试失败仍展示，不降级已提交费用；源采集失败维持原语义。
    gate_codes={'DATASET_CHANGED','INITIALIZATION_INCOMPLETE','TENCENT_CREDENTIAL_CHANGED',
        'TENCENT_ACCOUNT_UNAVAILABLE','TENCENT_ACTOR_REVOKED','TENCENT_COST_CONFIG_CHANGED','TENCENT_COST_CONTRACT_CHANGED',
        'TENCENT_COLLECTION_DISABLED','TENCENT_COLLECTION_REPLACED'}
    collection_jobs=[row for row in jobs if row.error_code not in gate_codes]
    latest_by_key={row.snapshot.get('period_key',row.month):row for row in collection_jobs}
    last_job={}
    for month,group in by_month.items():
        monthly=[p for p in group if p.granularity=='month']
        if monthly and len(group)>1:
            raise TencentError('TENCENT_COST_PERIOD_OVERLAP','费用期间存在日月重叠，请核查后重采完整月',409)
        if monthly:
            period_by_month[month]=monthly[0]
        else:
            begin=datetime.strptime(month+'-01','%Y-%m-%d').date()
            end=datetime.strptime(shifted_month(month,1)+'-01','%Y-%m-%d').date()
            expected={(begin+timedelta(days=i)).isoformat() for i in range((end-begin).days)}
            actual={p.period_key for p in group}
            due_dates=expected
            if config and config.frequency=='collection':
                due_dates={day for day in expected if day<current.date().isoformat()}
            basis=('bill_type','fee_type','dimensions','currency_source')
            valid=actual==expected and all(p.coverage.get('status')=='complete' for p in group)
            valid=valid and all(all(p.coverage.get(k)==group[0].coverage.get(k) for k in basis) for p in group)
            with localcontext() as ctx:
                ctx.prec=64
                total=sum((p.total for p in group),Decimal(0))
            period_by_month[month]=SimpleNamespace(month=month,total=total,
                coverage={**group[0].coverage,'status':'complete' if valid else 'incomplete'},
                granularity='day',latest_job_id=max(p.latest_job_id for p in group),
                update_time=max(p.update_time for p in group),
                covered_dates=sorted(actual),covered_through=max(actual),
                missing_dates=sorted(due_dates-actual))
        # 对每个实际日分别检查，其他日的成功不能遮住较早日的失败或待执行。
        current_by_key={p.period_key:p for p in group}
        relevant=[j for k,j in latest_by_key.items() if j.month==month and (
            j.id>monthly[0].latest_job_id if monthly else (k not in current_by_key or j.id>current_by_key[k].latest_job_id))]
        if relevant:
            last_job[month]=max(relevant,key=lambda j:(j.status in {'failed','blocked','isolated'},j.id))
    for job in jobs:
        if job.month not in by_month:last_job[job.month]=job

    def complete(period):
        return bool(period and period.coverage.get('status') == 'complete'
            and period.coverage.get('bill_type') == '1' and period.coverage.get('fee_type') == 'cost'
            and period.coverage.get('dimensions') == 'business')

    def compare_reason(month, target, *, allow_current_partial=False):
        period = period_by_month.get(month)
        other = period_by_month.get(target)
        if not period or not complete(other) or (not allow_current_partial and not complete(period)):
            return 'incomplete_coverage'
        for value in (other,) if allow_current_partial else (period, other):
            latest = last_job.get(value.month)
            if latest:
                return ('latest_collection_failed' if latest.status in {'failed', 'blocked', 'isolated'}
                    else 'latest_collection_pending')
        keys = ('bill_type', 'fee_type', 'dimensions', 'currency_source')
        if any(period.coverage.get(key) != other.coverage.get(key) for key in keys):
            return 'incomparable_basis'
        return None

    def comparison(month, target):
        reason = compare_reason(month, target)
        if reason:
            return percentage(None, None, reason)
        return percentage(period_by_month[month].total, period_by_month[target].total)

    months = []
    products = {}
    all_periods = {row.id: row for row in periods}
    selected_periods = {key: row for key, row in all_periods.items()
        if params.start_month <= row.month <= params.end_month}
    product_amounts = defaultdict(dict)
    last_month_product_names = {}
    last_month = shifted_month(this_month, -1)
    unidentified_months = set()
    with localcontext() as ctx:
        ctx.prec = 64
        for month in selected_months:
            period = period_by_month.get(month)
            job = last_job.get(month)
            due = month+'-02' if config and config.frequency in {'daily','weekly'} else shifted_month(month, 1) + '-03'
            status = 'complete' if complete(period) else 'missing'
            if period:
                if not complete(period): status = 'incomplete'
                if job:
                    if job.status in {'failed', 'blocked', 'isolated'}: status = 'failed_retained'
                    elif job.status in {'pending', 'running', 'retry_wait', 'queued'}: status = 'refreshing_retained'
            elif job:
                status = 'failed' if job.status in {'failed', 'blocked', 'isolated'} else 'pending'
            elif current.strftime('%Y-%m-%d') < due:
                status = 'not_due'
            months.append({'month': month, 'total': money(period.total) if period else None,
                'reconciliation_status': ('reconciled' if period.coverage.get('reconciled') else 'collected')
                    if period and period.granularity=='month' else 'unreconciled',
                **({'reconciling': month in reconciling_months} if view == 'coverage' else {}),
                'status': status, 'coverage_complete': complete(period), 'source_granularity': period.granularity if period else None,
                'covered_dates':getattr(period,'covered_dates',[]) if period else [],
                'covered_through':getattr(period,'covered_through',None) if period else None,
                'missing_dates':getattr(period,'missing_dates',[]) if period else [],
                'due_date': due, 'latest_success_at': utc_datetime(period.update_time) if period else None,
                'latest_job_id': str(period.latest_job_id) if period else None,
                'latest_task_status': (job or latest_display.get(month)).status if job or month in latest_display else None, 'error_code': (job or latest_display.get(month)).error_code if job or month in latest_display else None,
                'mom': comparison(month, shifted_month(month, -1)), 'yoy': comparison(month, shifted_month(month, -12))})
        for item in items:
            period = all_periods[item.period_id]
            mapped = item.mapping_status == 'mapped' and item.business_code
            if view == 'overview':
                if mapped:
                    amounts = product_amounts[period.month]
                    amounts[item.business_code] = amounts.get(item.business_code, Decimal(0)) + item.amount
                    if period.month == last_month:
                        last_month_product_names[item.business_code] = item.source_name
                elif item.amount:
                    unidentified_months.add(period.month)
            if item.period_id not in selected_periods:
                continue
            key = 'code:' + item.business_code if mapped else f'period:{period.id}:row:{item.row_no}'
            row = products.setdefault(key, {'key': key, 'source_name': item.source_name,
                'business_code': item.business_code, 'mapping_status': item.mapping_status, 'amounts': {}, 'total': Decimal(0)})
            row['source_name'] = item.source_name
            row['amounts'][period.month] = row['amounts'].get(period.month, Decimal(0)) + item.amount
            row['total'] += item.amount
        for row in products.values():
            row['total'] = money(row['total'])
            # 仅可靠BusinessCode有跨期身份，期间内行不能推导其他月的“产品为零”。
            row['amounts'] = {month: money(row['amounts'].get(month, Decimal(0)))
                if month in row['amounts'] or (row['mapping_status'] == 'mapped' and complete(period_by_month.get(month)))
                else None for month in selected_months}
            if view == 'overview' and row['mapping_status'] == 'mapped' and row['business_code']:
                code = row['business_code']
                row['comparisons'] = {}
                for month, amount in row['amounts'].items():
                    if amount is None:
                        continue
                    row['comparisons'][month] = {
                        label: percentage(product_amounts.get(month, {}).get(code, Decimal(0)),
                            product_amounts.get(target, {}).get(code, Decimal(0)), compare_reason(month, target))
                        for label, offset in (('mom', -1), ('yoy', -12))
                        for target in [shifted_month(month, offset)]
                    }
        total = sum((row.total for row in selected_periods.values()), Decimal(0))
        if view == 'overview':
            extra['metrics'] = dashboard_metrics(current, period_by_month, product_amounts, last_month_product_names,
                unidentified_months, complete, compare_reason)
    all_complete = all(row['status'] == 'complete' for row in months)
    return {'account': {'id': str(account.id), 'uin': account.uin, 'alias': account.alias},
        'start_month': params.start_month, 'end_month': params.end_month, 'currency': params.currency, 'unit': 'yuan',
        'basis': {'bill_type': '1', 'fee_type': 'cost', 'dimensions': 'business'},
        'known_total': money(total), 'complete_total': money(total) if all_complete else None,
        'coverage_complete': all_complete, 'months': months, 'products': list(products.values()), **extra}


@router.get('/accounts/{account_id}/cost-dashboard', operation_id='tencent_cost_dashboard_get',
    description='账月覆盖视图的 available_months 是该账号与币种已有费用记录的全部账月。'
        'reconciling 表示该账月存在等待执行、等待重试或执行中的核对任务。')
def get_dashboard(account_id: int, params: Annotated[DashboardViewQuery, Query()], request: Request,
    identity=Depends(require_action('tencent.cost.read')), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        epoch = require_dataset(db, lock=True)
        require_actor(db, identity)
        data = read_dashboard(db, account_id, params, view=params.view, dataset_epoch=epoch)
        request.state.tencent_target = data['account']['uin']
    return {'data': data, 'meta': {}}


def csv_cell(value):
    """不可信文本以电子表格文本导出；金额仅来自服务端Decimal格式化。"""
    text = '' if value is None else str(value)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')) else text


@router.get('/accounts/{account_id}/cost-export', operation_id='tencent_cost_export',
    response_class=Response, responses={200: {'content': {'text/csv': {}}, 'description': 'UTF-8全量产品月度CSV，带BOM'}})
def export_cost(account_id: int, params: Annotated[DashboardQuery, Query()], request: Request,
    identity=Depends(require_action('tencent.cost.export')), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        require_dataset(db, lock=True)
        require_actor(db, identity)
        data = read_dashboard(db, account_id, params)
        request.state.tencent_target = data['account']['uin']
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['主账号ID', '昵称', '账月', '币种', '费用口径', '覆盖状态', '产品名称', '产品编码（BusinessCode）', '产品映射', '费用（元）', '最近成功时间（UTC）', '来源粒度', '累计截止日期'])
    for month in data['months']:
        common = [data['account']['uin'], csv_cell(data['account']['alias']), month['month'], data['currency'],
            '费用账单 / 总费用 / 产品', STATUS_LABELS[month['status']]]
        rows = [row for row in data['products'] if row['amounts'][month['month']] is not None]
        if not rows:
            writer.writerow([*common, '有效零费用（无产品行）' if month['total'] == '0.00000000' else '',
                '', '', month['total'] or '', month['latest_success_at'] or '', month['source_granularity'] or '', month['covered_through'] or ''])
        for row in rows:
            writer.writerow([*common, csv_cell(row['source_name']), csv_cell(row['business_code']),
                {'mapped': '已映射', 'unmapped': '未映射', 'ambiguous': '同名歧义'}[row['mapping_status']],
                row['amounts'][month['month']], month['latest_success_at'] or '', month['source_granularity'] or '', month['covered_through'] or ''])
    filename = f"tencent-cost-{data['account']['uin']}-{params.start_month}-{params.end_month}.csv"
    return Response(content=('\ufeff' + output.getvalue()).encode('utf-8'), media_type='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'})
