"""按单日费用日历。核对账单的金额与单日费用回执分别读取。"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import and_, select

from app.persistence.models import TencentCostPeriod, TencentSyncAttempt, TencentSyncJob
from .cost_history import window
from .cost_scheduler import shanghai, shifted
from .errors import TencentError


def unconfirmed_daily_job():
    return and_(
        TencentSyncJob.kind == 'period', TencentSyncJob.status == 'failed',
        TencentSyncJob.error_code == 'TENCENT_COST_ZERO_UNCONFIRMED',
        TencentSyncJob.snapshot['granularity'].as_string() == 'day',
    )


def calendar_month(month, now):
    current = shanghai(now).date()
    if not '1970-01' <= month <= current.strftime('%Y-%m'):
        raise TencentError('TENCENT_COST_RANGE_INVALID', '请选择当前月或更早的账月', 422)
    start = date.fromisoformat(month + '-01')
    end = date.fromisoformat(shifted(month, 1) + '-01')
    return start, end, current


def complete_basis(coverage):
    return (coverage.get('status') == 'complete' and coverage.get('bill_type') == '1'
            and coverage.get('fee_type') == 'cost' and coverage.get('dimensions') == 'business')


def confirmed_day(coverage, day):
    return (complete_basis(coverage) and coverage.get('period_key') == day
            and coverage.get('granularity') == 'day' and coverage.get('timezone') == 'Asia/Shanghai'
            and coverage.get('currency_source') == 'declared-domestic-CNY'
            and coverage.get('begin') == day + 'T00:00:00+08:00'
            and coverage.get('end_exclusive') == (date.fromisoformat(day) + timedelta(days=1)).isoformat() + 'T00:00:00+08:00')


def billing_daily_totals(db, account_id, currency, start, end):
    periods = db.scalars(select(TencentCostPeriod).where(
        TencentCostPeriod.account_id == account_id, TencentCostPeriod.currency == currency,
        TencentCostPeriod.granularity == 'day', TencentCostPeriod.period_key.between(start, end),
    ))
    return {row.period_key: row.total for row in periods if confirmed_day(row.coverage, row.period_key)}


def daily_totals(db, account_id, currency, start, end, billing_totals=None):
    first_month, last_month = start[:7], end[:7]
    totals = {}
    jobs = list(db.scalars(select(TencentSyncJob).where(
        TencentSyncJob.account_id == account_id, TencentSyncJob.kind == 'period',
        TencentSyncJob.month.between(first_month, last_month), TencentSyncJob.status == 'succeeded',
        TencentSyncJob.snapshot['granularity'].as_string() == 'day',
        TencentSyncJob.snapshot['currency'].as_string() == currency,
    ).order_by(TencentSyncJob.finished_at, TencentSyncJob.id)))
    attempts = {}
    if jobs:
        attempts = {str(attempt_id): job_id for attempt_id, job_id in db.execute(
            select(TencentSyncAttempt.id, TencentSyncAttempt.job_id).where(
                TencentSyncAttempt.job_id.in_([job.id for job in jobs]), TencentSyncAttempt.status == 'succeeded',
            ))}
    for job in jobs:
        receipt = job.commit_receipt or {}
        period = job.snapshot.get('period_key', '')
        coverage = receipt.get('coverage') or {}
        if (not start <= period <= end or receipt.get('period_key') != period
                or receipt.get('granularity') != 'day' or receipt.get('currency') != currency
                or receipt.get('job_id') != str(job.id) or attempts.get(receipt.get('attempt_id')) != job.id
                or receipt.get('status') != 'committed' or not confirmed_day(coverage, period)
                or receipt.get('already_available')):
            continue
        try:
            amount = Decimal(receipt['total'])
        except (KeyError, InvalidOperation, TypeError):
            continue
        if amount.is_finite():
            totals[period] = (amount, 'collected' if job.task_type == 'daily_fill' else 'restored')
    if billing_totals is None:
        billing_totals = billing_daily_totals(db, account_id, currency, start, end)
    totals.update((day, (amount, 'collected')) for day, amount in billing_totals.items())
    return totals


def read_calendar(db, account_id, month, now, currency='CNY'):
    start, end, current = calendar_month(month, now)
    last_date = (end - timedelta(days=1)).isoformat()
    previous_date = (start - timedelta(days=1)).isoformat()
    billing_totals = billing_daily_totals(db, account_id, currency, previous_date, last_date)
    totals = daily_totals(db, account_id, currency, previous_date, last_date, billing_totals)
    month_bill = db.scalar(select(TencentCostPeriod).where(
        TencentCostPeriod.account_id == account_id, TencentCostPeriod.currency == currency,
        TencentCostPeriod.period_key == month, TencentCostPeriod.granularity == 'month',
    ))
    publish_billing = month == current.strftime('%Y-%m') and month_bill is None
    days, missing = [], []
    first_date = start.isoformat()
    period_key = TencentSyncJob.snapshot['period_key'].as_string()
    unconfirmed_days = set(db.scalars(select(period_key).where(
        unconfirmed_daily_job(), TencentSyncJob.account_id == account_id, TencentSyncJob.month == month,
        TencentSyncJob.snapshot['currency'].as_string() == currency,
        period_key.between(first_date, last_date),
    ).distinct()))
    month_amounts = [amount for day, (amount, _) in totals.items() if first_date <= day <= last_date]
    recorded_days = len(month_amounts)
    with localcontext() as ctx:
        ctx.prec = 64
        subtotal = sum(month_amounts, Decimal(0))
        average = subtotal / recorded_days if recorded_days else None
        upper_delta = abs(subtotal) * Decimal('0.2')
        for index in range((end - start).days):
            day = start + timedelta(days=index)
            day_key = day.isoformat()
            amount, source = totals.get(day_key, (None, None))
            previous, _ = totals.get((day - timedelta(days=1)).isoformat(), (None, None))
            trend = None
            average_level = None
            if amount is not None:
                # 交叉相乘，直接按未舍入的日均值和 20% 边界分类。
                delta = amount * recorded_days - subtotal
                average_level = 'within_average' if delta <= 0 else 'within_20_percent' if delta <= upper_delta else 'over_20_percent'
                if previous not in (None, 0) and amount != previous:
                    trend = 'up' if amount > previous else 'down'
            elif day < current:
                missing.append(day_key)
            pending_confirmation = amount is None and day < current and day_key in unconfirmed_days
            days.append({'date': day_key, 'total': None if amount is None else format(amount, '.8f'),
                         **({'pending_confirmation': True} if pending_confirmation else {}),
                         'source': source, 'trend': trend, 'average_level': average_level, 'future': day >= current})
        difference = (subtotal - month_bill.total if month_bill and complete_basis(month_bill.coverage)
                      and month_bill.coverage.get('reconciled') else None)
    fill_gaps = missing
    if publish_billing:
        fill_gaps = [day['date'] for day in days if not day['future'] and day['date'] not in billing_totals]
    source_start = window(now)['day_start']
    return {'month': month, 'currency': currency, 'days': days, 'missing_dates': missing,
            'fill_gap_dates': fill_gaps, 'fillable_dates': [day for day in fill_gaps if day >= source_start],
            'publish_billing': publish_billing,
            'daily_average': format(average, '.8f') if average is not None else None,
            'differs_from_reconciled': difference is not None and difference != 0,
            'reconciliation_difference': format(difference, '.8f') if difference is not None else None}
