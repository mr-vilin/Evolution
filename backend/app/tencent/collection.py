"""固定采集计划。在账号配置锁内生成期间、依赖和下一计划点。"""
from calendar import monthrange
from datetime import datetime, time, timedelta, timezone
import hashlib
import uuid

from sqlalchemy import func, or_, select, true

from app.persistence.models import TencentCostPeriod, TencentSyncAttempt, TencentSyncJob
from .cost_policy import effective_policy
from .cost_scheduler import SHANGHAI, eligible, period_snapshot, shanghai, shifted
from .errors import TencentError

AUTOMATIC = ('daily', 'monthly')
ACTIVE = ('pending', 'retry_wait', 'running')
RECONCILIATION_TASK_TYPES = ('monthly', 'reconcile')
STOP_REASON = 'TENCENT_COLLECTION_DISABLED'


def pending_reconciliation(db, config_id, epoch, month):
    return db.scalar(select(TencentSyncJob).where(
        TencentSyncJob.config_id == config_id, TencentSyncJob.dataset_epoch == epoch,
        TencentSyncJob.kind == 'period', TencentSyncJob.month == month,
        TencentSyncJob.status.in_(ACTIVE),
        or_(TencentSyncJob.task_type.in_(RECONCILIATION_TASK_TYPES),
            TencentSyncJob.snapshot['retries_reconciliation'].as_boolean() == true()),
    ).order_by(TencentSyncJob.id).limit(1).with_for_update())


def month_point(day, reconcile_day):
    last = monthrange(day.year, day.month)[1]
    return datetime.combine(day.replace(day=min(last, reconcile_day)), time(1), SHANGHAI)


def new_job(db, account, config, epoch, task_type, period, key, now, actor, request_id,
            *, predecessor=None, planned=None, extra=None):
    granularity = 'day' if len(period) == 10 else 'month'
    identity = 'system-' + task_type if task_type in AUTOMATIC else 'current-admin-allowlist'
    snapshot = period_snapshot(account, config, epoch, period[:7], granularity=granularity,
                               period_key=period, actor_id=actor, execution_identity=identity, accepted_at=now)
    snapshot.update(request_namespace='collection-v1', scheduled_at=(planned or now).isoformat() + 'Z',
                    task_type=task_type, **(extra or {}))
    job = TencentSyncJob(account_id=account.id, config_id=config.id, dataset_epoch=epoch,
                         task_type=task_type, month=period[:7], snapshot=snapshot, status='pending',
                         request_id=request_id, idempotency_key=key, predecessor_id=predecessor,
                         priority=0 if task_type in AUTOMATIC else 10)
    db.add(job)
    db.flush()
    return job


def auto_job(db, account, config, epoch, kind, period, planned, now, *, predecessor=None, reopen=False):
    key = 'collection:' + kind + ':' + period
    # 自动身份跨组织初始化世代按账期防重，历史成功费用继续有效。
    job = db.scalar(select(TencentSyncJob).where(TencentSyncJob.config_id == config.id,
                    TencentSyncJob.idempotency_key == key).order_by(TencentSyncJob.id.desc()).limit(1).with_for_update())
    planned = planned.astimezone(timezone.utc).replace(tzinfo=None)
    if job is None:
        if kind=='monthly':
            verified=db.scalar(select(TencentCostPeriod.latest_job_id).where(
                TencentCostPeriod.account_id==account.id, TencentCostPeriod.currency==config.currency,
                TencentCostPeriod.period_key==period, TencentCostPeriod.coverage['reconciled'].as_boolean()==true()))
            if verified:
                return db.get(TencentSyncJob, verified), 0
        return new_job(db, account, config, epoch, kind, period, key, now, 'system:tencent-' + kind,
                       str(uuid.uuid4()), predecessor=predecessor, planned=planned), 1
    if reopen and job.status=='running' and job.snapshot.get('control_revision')!=config.control_revision:
        job.snapshot={**job.snapshot,'resume_control_revision':config.control_revision}
    if reopen and job.status in ('stopped', 'failed'):
        snapshot = period_snapshot(account, config, epoch, period[:7], actor_id='system:tencent-' + kind,
                                   execution_identity='system-' + kind, granularity='day' if kind=='daily' else 'month',
                                   period_key=period, accepted_at=now)
        job.snapshot = {**job.snapshot, **snapshot, 'request_namespace':'collection-v1',
                        'scheduled_at':planned.isoformat() + 'Z', 'attempt_offset':db.scalar(
                            select(func.count()).select_from(TencentSyncAttempt).where(TencentSyncAttempt.job_id==job.id))}
        job.status, job.error_code, job.finished_at = 'pending', None, None
        job.started_at = job.deadline_at = job.next_attempt_at = None
        job.dataset_epoch, job.predecessor_id = epoch, predecessor
        return job, 1
    return job, 0


def schedule(db, account, config, epoch, now, *, reset=False, reopen=False, skip_month=None):
    local = shanghai(now)
    cursor = config.next_collection_at
    if cursor is not None and cursor > now and not reset:
        return 0
    point = local if cursor is None or reset else shanghai(cursor)
    first = True
    created = 0
    finished = db.scalars(select(TencentSyncJob).where(
        TencentSyncJob.config_id == config.id, TencentSyncJob.dataset_epoch == epoch,
        TencentSyncJob.snapshot['deferred_automatic_reconciliation']['planned_at'].as_string().is_not(None),
        TencentSyncJob.status.not_in(ACTIVE),
    ).with_for_update())
    for job in finished:
        plan = job.snapshot['deferred_automatic_reconciliation']
        if job.status != 'succeeded':
            if pending_reconciliation(db, config.id, epoch, job.month):
                continue
            _, count = auto_job(db, account, config, epoch, 'monthly', job.month,
                                datetime.fromisoformat(plan['planned_at']), now, predecessor=plan['predecessor_id'])
            created += count
        job.snapshot = {key: value for key, value in job.snapshot.items()
                        if key != 'deferred_automatic_reconciliation'}
    # 每轮最多推进 64 个计划点，后续轮询从已提交游标继续。
    for _ in range(64):
        if point > local:
            break
        midnight = point.replace(hour=0,minute=0,second=0,microsecond=0)
        yesterday = (midnight.date() - timedelta(days=1)).isoformat()
        daily, count = auto_job(db, account, config, epoch, 'daily', yesterday, midnight, now, reopen=reopen)
        created += count
        monthly = month_point(point.date(), config.reconcile_day)
        if (point == monthly or (first and monthly <= point)) and point.strftime('%Y-%m')!=skip_month:
            target = shifted(point.strftime('%Y-%m'), -1)
            planned = point if point.date() > monthly.date() else monthly
            existing = pending_reconciliation(db, config.id, epoch, target)
            if existing is not None and existing.task_type != 'monthly':
                if 'deferred_automatic_reconciliation' not in existing.snapshot:
                    existing.snapshot = {**existing.snapshot, 'deferred_automatic_reconciliation': {
                        'planned_at': planned.isoformat(), 'predecessor_id': daily.id,
                    }}
            else:
                _, count = auto_job(db, account, config, epoch, 'monthly', target,
                                    planned, now, predecessor=daily.id, reopen=reopen)
                created += count
        if point < monthly and monthly.date() == point.date():
            point = monthly
        else:
            point = midnight + timedelta(days=1)
        reopen = False
        first = False
    config.next_collection_at = point.astimezone(timezone.utc).replace(tzinfo=None)
    return created


def stop_automatic(db, config, now):
    jobs = db.scalars(select(TencentSyncJob).where(TencentSyncJob.config_id == config.id,
        TencentSyncJob.task_type.in_(AUTOMATIC), TencentSyncJob.status.in_(('pending','retry_wait'))).with_for_update())
    for job in jobs:
        job.status, job.error_code, job.finished_at, job.next_attempt_at = 'stopped', STOP_REASON, now, None
        if config.active_job_id == job.id:
            config.active_job_id = None
    config.next_collection_at = None


def manual_months(db, account, config, epoch, start, end, token, now, actor, request_id):
    if not '1970-01' <= start <= end <= eligible(now):
        raise TencentError('TENCENT_MONTH_NOT_ELIGIBLE', '请选择已开放的完整账月，上月从每月3日起可采集', 422)
    prefix = 'collection:manual:' + hashlib.sha256(token.encode()).hexdigest() + ':'
    existing = list(db.scalars(select(TencentSyncJob).where(TencentSyncJob.config_id==config.id,
        TencentSyncJob.dataset_epoch==epoch, TencentSyncJob.idempotency_key.startswith(prefix)).order_by(TencentSyncJob.id)))
    if existing:
        if (existing[0].month, existing[-1].month) != (start, end):
            raise TencentError('TENCENT_IDEMPOTENCY_CONFLICT', '该请求标识已用于其他月份范围', 409)
        return existing
    queued = db.scalar(select(func.count()).select_from(TencentSyncJob).where(TencentSyncJob.config_id==config.id,
                       TencentSyncJob.kind=='period', TencentSyncJob.status.in_(ACTIVE)))
    count = (int(end[:4])-int(start[:4]))*12 + int(end[5:])-int(start[5:])+1
    if count + queued > effective_policy(config.run_policy)['queue_limit']:
        raise TencentError('TENCENT_COST_QUEUE_FULL', '待处理月份超出队列容量，请分段提交或等待已有任务完成', 429)
    jobs = []
    for index in range(count):
        month = shifted(start, index)
        jobs.append(new_job(db, account, config, epoch, 'manual', month, prefix + month, now, actor,
                            request_id, predecessor=jobs[-1].id if jobs else None))
    return jobs
