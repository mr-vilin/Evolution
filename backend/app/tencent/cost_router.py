"""腾讯云日/月期间的可靠受理和一致查询接口。"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
import hashlib
from typing import Annotated, Literal
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func, and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, load_only
from app.config import get_settings
from app.dependencies import get_runtime
from app.persistence.models import (TencentAccount, TencentSyncConfig, TencentSyncJob,
    TencentSyncAttempt, TencentCostPeriod, TencentCostItem, ChangeLog)
from app.sync.change_records import executor_name
from app.web import utc_datetime
from .access import require_action, require_dataset, require_account, require_actor
from .errors import TencentError
from .credentials import load_credential
from .cost_policy import CostRunPolicy, effective_policy
from .cost_calendar import complete_basis, read_calendar, unconfirmed_daily_job
from .cost_scheduler import period_snapshot, accept_batch, shifted, next_point, eligible, shanghai
from .collection import ACTIVE, new_job, pending_reconciliation, manual_months, schedule, stop_automatic

router = APIRouter(prefix='/admin/api/tencent', tags=['腾讯云成本'])


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def latest_month(now=None):
    current = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('Asia/Shanghai'))
    month_start = current.date().replace(day=1)
    end = month_start - timedelta(days=1)
    if current.day < 3:
        end = end.replace(day=1)-timedelta(days=1)
    return end.strftime('%Y-%m')


def month_scope(month):
    try:
        begin = datetime.strptime(month, '%Y-%m')
    except ValueError:
        raise TencentError('TENCENT_MONTH_INVALID', '请选择有效完整账月', 422) from None
    if month < '1970-01' or month > latest_month():
        raise TencentError('TENCENT_MONTH_NOT_ELIGIBLE', '该账月尚未到同步日或超出支持日期', 422)
    end = begin.replace(year=begin.year+1, month=1) if begin.month == 12 else begin.replace(month=begin.month+1)
    return begin, end


class CostConfigBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0, strict=True)
    is_enabled: bool = Field(strict=True)
    frequency: Literal['manual','monthly','daily','weekly','collection'] = 'collection'
    reconcile_day: int = Field(default=3, ge=3, le=31, strict=True)
    execution_time: str = Field(default='13:30',pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$',strict=True)
    currency: Literal['CNY'] = 'CNY'
    run_policy: CostRunPolicy | None = None


class CostJobBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: str | None = Field(default=None,pattern=r'^\d{4}-(0[1-9]|1[0-2])-([012][0-9]|3[01])$',strict=True)
    month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$', strict=True)
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$', strict=True)


def config_data(row,db=None):
    latest=db.scalar(select(TencentSyncJob).where(TencentSyncJob.config_id==row.id,TencentSyncJob.kind=='period',
        TencentSyncJob.status=='succeeded').order_by(TencentSyncJob.finished_at.desc(),TencentSyncJob.id.desc()).limit(1)) if row and db else None
    last_success=db.scalar(select(func.max(TencentSyncJob.finished_at)).where(TencentSyncJob.account_id==row.account_id,
        TencentSyncJob.kind=='period',TencentSyncJob.status=='succeeded')) if row and db else None
    return {'id': str(row.id) if row else None, 'revision': row.revision if row else 0,
        'is_enabled': bool(row.is_enabled) if row else False, 'frequency': row.frequency if row else 'manual',
        'currency': row.currency if row else 'CNY',
        'latest_eligible_month': eligible(utcnow()) if row and row.frequency=='collection' else latest_month(),
        'reconcile_day':row.reconcile_day if row else 3,
        'execution_time':row.execution_time if row else '13:30','timezone':'Asia/Shanghai',
        'schedule_start_month':row.schedule_start_month if row else None,
        'latest_eligible_date':(utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Asia/Shanghai')).date()-timedelta(days=1)).isoformat(),
        'next_execution_at':utc_datetime(next_point(utcnow(),row.execution_time,row.frequency)).isoformat() if row and row.is_enabled and row.frequency in {'monthly','daily','weekly'} else None,
        'run_policy': effective_policy(row.run_policy if row else None),
        'last_success_month': row.last_success_month if row else None,
        'last_success_period':latest.snapshot.get('period_key',latest.month) if latest else None,
        'last_success_granularity':latest.snapshot.get('granularity','month') if latest else None,
        'last_success_at':utc_datetime(last_success).isoformat() if last_success else None}


def readable_account(db, account_id):
    require_dataset(db)
    account=db.get(TencentAccount, account_id)
    if account is None:
        raise TencentError('TENCENT_ACCOUNT_NOT_FOUND', '腾讯云账号不存在', 404)
    return account


@router.get('/accounts/{account_id}/cost-config', operation_id='tencent_cost_config_get')
def get_config(account_id: int, request: Request, identity=Depends(require_action('tencent.cost.read')), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        request.state.tencent_target=readable_account(db, account_id).uin
        row = db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id, TencentSyncConfig.business=='cost'))
        return {'data': config_data(row,db), 'meta': {}}


@router.put('/accounts/{account_id}/cost-config', operation_id='tencent_cost_config_update')
def update_config(account_id: int, body: CostConfigBody, request: Request, identity=Depends(require_action('tencent.config.update', write=True)), runtime=Depends(get_runtime), settings=Depends(get_settings)):
    try:
        with runtime.sessions.begin() as db:
            epoch = require_dataset(db, lock=True)
            account = db.scalar(select(TencentAccount).where(TencentAccount.id==account_id).with_for_update())
            if account is None: raise TencentError('TENCENT_ACCOUNT_NOT_FOUND', '腾讯云账号不存在', 404)
            request.state.tencent_target=account.uin
            require_actor(db, identity)
            if body.is_enabled and (not account.is_enabled or account.verification_status!='verified'):
                raise TencentError('TENCENT_ACCOUNT_UNAVAILABLE', '请先启用账号并验证归属')
            row = db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id, TencentSyncConfig.business=='cost').with_for_update())
            if body.revision != (row.revision if row else 0):
                raise TencentError('TENCENT_CONFIG_CONFLICT', '配置已变更，请刷新后重试', 409)
            if body.is_enabled:
                load_credential(account, settings)
            before = config_data(row)
            now = utcnow()
            enable_plan = body.frequency == 'collection' and body.is_enabled and (
                row is None or not row.is_enabled or row.frequency != 'collection')
            date_changed = row is not None and row.reconcile_day != body.reconcile_day
            if date_changed and row.is_enabled and row.frequency == 'collection' and body.is_enabled:
                # 先按旧计划推进停机期间确实到期的事件，随后切换未来计划。
                local_month=shanghai(now).strftime('%Y-%m')
                while row.next_collection_at and row.next_collection_at <= now:
                    schedule(db, account, row, epoch, now, skip_month=local_month)
            policy = body.run_policy.model_dump() if body.run_policy else effective_policy(row.run_policy if row else None)
            if row is None:
                row = TencentSyncConfig(account_id=account_id, business='cost', revision=1, control_revision=1, generation=0)
                db.add(row)
            else:
                if row.is_enabled != body.is_enabled:
                    row.control_revision += 1
                if date_changed or row.is_enabled != body.is_enabled or effective_policy(row.run_policy)!=policy or row.frequency!=body.frequency or (body.frequency!='collection' and row.execution_time!=body.execution_time):
                    row.revision += 1
            row.is_enabled, row.frequency, row.currency = body.is_enabled, body.frequency, body.currency
            row.execution_time=body.execution_time
            row.reconcile_day=body.reconcile_day
            if body.frequency == 'collection':
                row.execution_time = '00:00'
                policy = effective_policy()
            else:
                row.next_collection_at = None
            if body.is_enabled and body.frequency=='monthly' and not row.schedule_start_month:
                row.schedule_start_month=shifted(latest_month(),-1)
            if body.is_enabled and body.frequency in {'daily','weekly'} and row.schedule_start_date is None:
                local=utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Asia/Shanghai'))
                row.schedule_start_date=date.fromisoformat(shifted(local.strftime('%Y-%m'),-1)+'-01')
            row.run_policy=policy
            db.flush()
            if body.frequency == 'collection':
                if not body.is_enabled:
                    stop_automatic(db, row, now)
                elif enable_plan or date_changed:
                    schedule(db, account, row, epoch, now, reset=True, reopen=enable_plan)
            result = config_data(row)
            db.add(ChangeLog(object_type='tencent_config', object_id=str(row.id), source='admin', actor='admin:'+identity.open_id,
                before_data=before, after_data=result, committed_at=utcnow()))
    except IntegrityError:
        raise TencentError('TENCENT_CONFIG_CONFLICT', '配置已变更，请刷新后重试', 409) from None
    return {'data': result, 'meta': {}}


def reconciliation_data(receipt):
    reconciliation = (receipt or {}).get('reconciliation')
    if reconciliation and reconciliation.get('missing_days') and 'previous_total' in reconciliation:
        with localcontext() as ctx:
            ctx.prec = 64
            previous_total = Decimal(reconciliation['previous_total'] or '0')
            adjustment = Decimal(reconciliation['total']) - previous_total
        reconciliation = {**reconciliation, 'adjustment_amount': format(adjustment, '.8f')}
    return reconciliation


def attempt_summary(attempt):
    output = attempt.execution_output
    result = {key: output[key] for key in ('row_count', 'total', 'currency') if key in output} if output else None
    if result is not None and output.get('reconciliation'):
        reconciliation = reconciliation_data(output)
    else:
        reconciliation = None
    return {'id': str(attempt.id), 'attempt_no': attempt.attempt_no, 'status': attempt.status,
            'error_code': attempt.error_code, 'started_at': utc_datetime(attempt.started_at),
            'finished_at': utc_datetime(attempt.finished_at), 'execution_output': result, 'reconciliation': reconciliation}


def execution_summary(attempts):
    latest = attempts[-1] if attempts else None
    return {'attempt_count': len(attempts),
            'first_started_at': utc_datetime(attempts[0].started_at) if attempts else None,
            'latest_started_at': utc_datetime(latest.started_at) if latest else None,
            'latest_attempt': attempt_summary(latest) if latest else None}


def job_executor_name(db, job):
    snapshot = job.snapshot
    if snapshot.get('execution_identity', '').startswith('system-'):
        return '系统'
    actor = snapshot.get('actor_id')
    name = executor_name(db, actor) if actor else None
    return None if name == actor else name


def daily_cost_unconfirmed(job):
    return (job.kind == 'period' and job.status == 'failed' and job.snapshot.get('granularity') == 'day'
            and job.error_code == 'TENCENT_COST_ZERO_UNCONFIRMED')


def job_data(job, predecessor_status=None):
    reconciliation = reconciliation_data(job.commit_receipt)
    display_status = job.status
    if daily_cost_unconfirmed(job):
        display_status = 'abnormal'
    elif job.status == 'pending' and job.predecessor_id and predecessor_status not in ('succeeded', 'failed'):
        display_status = 'waiting_daily' if job.task_type == 'monthly' else 'waiting_previous'
    return {'requested_scope':job.snapshot.get('requested_scope'),'requested_periods':job.snapshot.get('requested_periods',[]),
        'expanded':job.snapshot.get('expanded',False),'expansion_reasons':job.snapshot.get('expansion_reasons',[]),
        'outside_known_source_window':job.snapshot.get('outside_known_source_window',[]),'not_due':job.snapshot.get('not_due',[]),
        'origin_status':'unknown','earlier_history_unknown':True,
        'scope_status':('complete' if job.status=='succeeded' and not job.snapshot.get('deferred_periods') and not job.snapshot.get('not_due') and not job.snapshot.get('deferred_months') and not job.snapshot.get('blocked_months') and not job.snapshot.get('blocked_periods') and (not job.snapshot.get('outside_known_source_window') or job.snapshot.get('request_namespace')=='manual-range-v1') else 'partial' if job.status in {'failed','partial_failed'} else 'pending'),
        'kind':job.kind,'parent_job_id':str(job.parent_job_id) if job.parent_job_id else None,
        'periods':job.snapshot.get('periods'), 'period_key':job.snapshot.get('period_key',job.month), 'granularity':job.snapshot.get('granularity','month'),
        'deferred_periods':job.snapshot.get('deferred_periods',[]), 'blocked_periods':job.snapshot.get('blocked_periods',[]),
        'months':job.snapshot.get('months') if job.kind=='batch' else None,
        'deferred_months':job.snapshot.get('deferred_months') if job.kind=='batch' else None,
        'scheduled_at':job.snapshot.get('scheduled_at'), 'task_type':job.task_type,
        'display_status': display_status,
        'reconciliation':reconciliation,
        'blocked_months':job.snapshot.get('blocked_months',[]) if job.kind=='batch' else None,
        'id': str(job.id), 'account_id': str(job.account_id), 'config_id': str(job.config_id), 'month': job.month,
        'status': job.status, 'error_code': job.error_code, 'create_time': utc_datetime(job.create_time),
        'started_at': utc_datetime(job.started_at), 'finished_at': utc_datetime(job.finished_at),
        'next_attempt_at':utc_datetime(job.next_attempt_at),'deadline_at':utc_datetime(job.deadline_at),
        'queue_deadline_at':utc_datetime(job.queue_deadline_at),
        'source_job_id':str(job.source_job_id) if job.source_job_id is not None else None}


@router.post('/accounts/{account_id}/cost-jobs', status_code=202, operation_id='tencent_cost_job_create')
def create_job(account_id: int, body: CostJobBody, request: Request, response: Response,
    identity=Depends(require_action('tencent.cost.rerun', write=True)), runtime=Depends(get_runtime)):
    return accept_job(account_id,body,request,response,identity,runtime)


class CostRerunBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    idempotency_key: str = Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$',strict=True)
    reason: Literal['after_fix','refresh_result']


@router.post('/cost-jobs/{job_id}/rerun',status_code=202,operation_id='tencent_cost_job_rerun')
def rerun_job(job_id: int,body: CostRerunBody,request: Request,response: Response,
    identity=Depends(require_action('tencent.cost.rerun',write=True)),runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        require_dataset(db)
        source=db.get(TencentSyncJob,job_id)
        if source is None:raise TencentError('TENCENT_JOB_NOT_FOUND','费用任务不存在',404)
        if source.kind=='batch':raise TencentError('TENCENT_BATCH_RERUN_PERIOD','请分别重跑失败账月或新建立即执行批次',422)
        account_id,month=source.account_id,source.month
        day=source.snapshot.get('period_key') if source.snapshot.get('granularity')=='day' else None
    return accept_job(account_id,CostJobBody(month=month,day=day,idempotency_key=body.idempotency_key),request,response,identity,runtime,
        source_job_id=job_id,reason=body.reason)


def accept_job(account_id,body,request,response,identity,runtime,*,source_job_id=None,reason=None):
    if body.day:
        try:day=datetime.strptime(body.day,'%Y-%m-%d').date()
        except ValueError:raise TencentError('TENCENT_DAY_INVALID','请选择有效自然日',422) from None
        cutoff=utcnow().replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Asia/Shanghai')).date()-timedelta(days=1)
        if body.day[:7]!=body.month or not '1970-01-01'<=body.day<=cutoff.isoformat():
            raise TencentError('TENCENT_DAY_NOT_ELIGIBLE','只能采集所属月份截至昨日的自然日',422)
    else:month_scope(body.month)
    with runtime.sessions.begin() as db:
        epoch = require_dataset(db, lock=True)
        account = require_account(db, account_id, epoch=epoch, lock=True)
        require_actor(db, identity)
        request.state.tencent_target=account.uin
        if source_job_id is not None:
            source=db.get(TencentSyncJob,source_job_id)
            if source is None or source.account_id!=account_id or source.month!=body.month:
                raise TencentError('TENCENT_JOB_NOT_FOUND','原费用任务不存在',404)
            if source.status not in {'succeeded','failed'}:
                raise TencentError('TENCENT_JOB_NOT_TERMINAL','请等待原任务结束后重跑',409)
        config = db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id, TencentSyncConfig.business=='cost').with_for_update())
        if config is None or (config.frequency!='collection' and not config.is_enabled) or config.currency!='CNY':
            raise TencentError('TENCENT_COST_DISABLED', '请先启用有效的成本配置')
        # 先定位原意图，再解释当前范围；已受理日不会在重试中扩大成整月。
        target=body.day or body.month
        granularity='day' if body.day else 'month'
        existing = db.scalar(select(TencentSyncJob).where(TencentSyncJob.config_id==config.id, TencentSyncJob.dataset_epoch==epoch, TencentSyncJob.kind=='period',or_(TencentSyncJob.idempotency_key=='manual-period:'+hashlib.sha256(body.idempotency_key.encode()).hexdigest(),
            and_(TencentSyncJob.idempotency_key==body.idempotency_key,TencentSyncJob.snapshot['request_namespace'].as_string().is_(None)))).with_for_update())
        if existing:
            if existing.snapshot.get('requested_period_key',existing.snapshot.get('period_key',existing.month))!=target or existing.source_job_id!=source_job_id:
                raise TencentError('TENCENT_IDEMPOTENCY_CONFLICT', '该请求标识已用于不同账月', 409)
            result = job_data(existing)
        else:
            reconcile_retry = source_job_id is not None and (
                source.task_type in {'monthly', 'reconcile'} or source.snapshot.get('retries_reconciliation'))
            if reconcile_retry and pending_reconciliation(db, config.id, epoch, body.month):
                raise TencentError('TENCENT_COST_RECONCILIATION_PENDING', '该月已有核对任务，请查看采集任务', 409)
            if body.day and config.frequency not in {'daily','weekly','collection'}:
                raise TencentError('TENCENT_DAY_MODE_INVALID','单日采集仅适用于每日或每周模式；当前模式请采集完整到期月',422)
            policy=effective_policy(config.run_policy)
            queued=db.scalar(select(func.count()).select_from(TencentSyncJob).where(
                TencentSyncJob.config_id==config.id,TencentSyncJob.dataset_epoch==epoch,
                TencentSyncJob.status.in_(['pending','running','retry_wait'])))
            if queued>=policy['queue_limit']:
                raise TencentError('TENCENT_COST_QUEUE_FULL','本配置待处理任务已达上限，请等待任务完成',429)
            requested=target
            daily_fill = source_job_id is not None and source.task_type == 'daily_fill'
            rerun_unconfirmed_day = source_job_id is not None and daily_cost_unconfirmed(source)
            calendar_only = False
            if granularity=='day' and not daily_fill and db.scalar(select(TencentCostPeriod.id).where(TencentCostPeriod.account_id==account_id,
                TencentCostPeriod.month==body.month,TencentCostPeriod.currency==config.currency,TencentCostPeriod.granularity=='month').with_for_update(read=True)) is not None:
                if rerun_unconfirmed_day and config.frequency == 'collection':
                    calendar_only = True
                else:
                    granularity,target='month',body.month
            snapshot=period_snapshot(account,config,epoch,body.month,granularity=granularity,period_key=target,actor_id=identity.open_id,
                execution_identity='current-admin-allowlist',source_job_id=source_job_id,reason=reason,accepted_at=utcnow())
            from .cost_history import window
            snapshot['month_zero_eligible']=body.month>=window(utcnow())['month_start']
            snapshot['requested_period_key']=requested
            if config.frequency=='collection':
                snapshot['task_type']='manual'
                snapshot['scheduled_at']=utcnow().isoformat()+'Z'
                if daily_fill or calendar_only:
                    snapshot['task_type'] = 'daily_fill'
                    snapshot['publish_billing'] = daily_fill and source.snapshot.get('publish_billing', False)
                if reconcile_retry:
                    snapshot['retries_reconciliation']=True
                    if source.task_type == 'reconcile':
                        snapshot['task_type'] = 'reconcile'
            job = TencentSyncJob(config_id=config.id, account_id=account.id, dataset_epoch=epoch, idempotency_key='manual-period:'+hashlib.sha256(body.idempotency_key.encode()).hexdigest(),
                month=body.month, task_type=snapshot.get('task_type'), priority=10 if snapshot.get('task_type') else 0,
                source_job_id=source_job_id, status='pending', snapshot=snapshot, request_id=request.state.tencent_request_id,
                queue_deadline_at=utcnow()+timedelta(seconds=snapshot['policy']['queue_deadline_seconds']))
            db.add(job)
            db.flush()
            db.refresh(job)
            result = job_data(job)
            db.add(ChangeLog(object_type='tencent_job', object_id=str(job.id), source='admin', actor='admin:'+identity.open_id,
                before_data=None, after_data={'status':'pending','month':job.month,'config_id':str(config.id)}, committed_at=utcnow()))
    location = '/admin/api/tencent/cost-jobs/'+result['id']
    response.headers['Location'] = location
    return {'data': {**result, 'status_url': location}, 'meta': {}}


@router.get('/cost-jobs/{job_id}', operation_id='tencent_cost_job_get',
    description='补采单日费用批次的执行次数汇总本批次单日尝试，首次执行时间取同账月至本批次的最早单日补采时间，'
                'batch_started_at 为本批次最早单日执行时间。')
def get_job(job_id: int, request: Request, identity=Depends(require_action('tencent.job.read')), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        require_dataset(db)
        job = db.get(TencentSyncJob, job_id)
        if job is None: raise TencentError('TENCENT_JOB_NOT_FOUND', '费用任务不存在', 404)
        request.state.tencent_target=readable_account(db,job.account_id).uin
        attempts = db.scalars(select(TencentSyncAttempt).where(TencentSyncAttempt.job_id==job.id).order_by(TencentSyncAttempt.attempt_no)).all()
        previous=db.get(TencentSyncJob,job.predecessor_id) if job.predecessor_id else None
        children = list(db.scalars(select(TencentSyncJob).where(
            TencentSyncJob.parent_job_id == job.id,
        ).order_by(TencentSyncJob.id))) if job.kind == 'batch' else []
        extra = {}
        child_data = [job_data(child) for child in children]
        if job.kind == 'batch' and job.task_type == 'daily_fill':
            confirmed = {child.snapshot['period_key'] for child in children if child.status == 'succeeded'}
            extra['missing_daily_dates'] = sorted(set(job.snapshot['missing_daily_dates']) - confirmed)
            if children:
                attempts_by_child = defaultdict(list)
                child_attempts = db.scalars(select(TencentSyncAttempt).options(load_only(
                    TencentSyncAttempt.job_id, TencentSyncAttempt.attempt_no, TencentSyncAttempt.status,
                    TencentSyncAttempt.error_code, TencentSyncAttempt.started_at, TencentSyncAttempt.finished_at,
                    TencentSyncAttempt.execution_output,
                )).where(TencentSyncAttempt.job_id.in_([child.id for child in children]))
                    .order_by(TencentSyncAttempt.job_id, TencentSyncAttempt.attempt_no))
                for attempt in child_attempts:
                    attempts_by_child[attempt.job_id].append(attempt)
                for child, summary in zip(children, child_data):
                    summary.update(execution_summary(attempts_by_child[child.id]))
            batch_started_at = min((child['first_started_at'] for child in child_data if child['first_started_at']), default=None)
            batch = aliased(TencentSyncJob)
            first_started_at = db.scalar(select(func.min(TencentSyncAttempt.started_at))
                .join(TencentSyncJob, TencentSyncAttempt.job_id == TencentSyncJob.id)
                .join(batch, TencentSyncJob.parent_job_id == batch.id)
                .where(batch.config_id == job.config_id, batch.dataset_epoch == job.dataset_epoch,
                       batch.month == job.month, batch.kind == 'batch', batch.task_type == 'daily_fill',
                       batch.snapshot['currency'].as_string() == job.snapshot['currency'], batch.id <= job.id))
            extra.update(attempt_count=sum(child['attempt_count'] for child in child_data),
                         first_started_at=utc_datetime(first_started_at), batch_started_at=batch_started_at)
        return {'data': {**job_data(job, previous.status if previous else None), **execution_summary(attempts), **extra, 'executor_name':job_executor_name(db, job), 'children':child_data, 'attempts': [{'id':str(row.id), 'attempt_no':row.attempt_no,
            'status':row.status, 'execution_input':row.execution_input, 'execution_output':row.execution_output,
            'reconciliation':reconciliation_data(row.execution_output),
            'return_state':row.return_state,
            'input_capture_status':'CAPTURED',
            'output_capture_status':('CAPTURED' if row.execution_output is not None else 'FAILED') if row.return_state=='VALUE' else 'NO_CONTENT' if row.return_state=='NOT_RETURNED' else 'UNAVAILABLE',
            'request_id':row.request_id, 'failure_evidence':row.failure_evidence,
            'error_code':row.error_code, 'started_at':utc_datetime(row.started_at), 'finished_at':utc_datetime(row.finished_at)} for row in attempts]}, 'meta': {}}


@router.get('/accounts/{account_id}/cost-jobs', operation_id='tencent_cost_job_list')
def list_jobs(account_id: int, request: Request, page: int=Query(1,ge=1), page_size: int=Query(100,ge=1,le=100),
    collection: bool=False, task_type: Literal['daily','monthly','manual','reconcile','daily_fill'] | None=None,
    status: Literal['pending','running','retry_wait','succeeded','failed','abnormal','stopped','waiting_daily','waiting_previous','waiting'] | None=Query(
        None, description='任务状态。waiting 匹配全部排队、前序等待和等待重试的任务。abnormal 匹配单日费用待确认。'),
    identity=Depends(require_action('tencent.job.read')), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        request.state.tencent_target=readable_account(db, account_id).uin
        previous = aliased(TencentSyncJob)
        stmt=select(TencentSyncJob,previous.status).outerjoin(previous,previous.id==TencentSyncJob.predecessor_id).where(TencentSyncJob.account_id==account_id)
        if collection:
            stmt=stmt.where(or_(
                and_(TencentSyncJob.kind == 'period',
                     or_(TencentSyncJob.task_type != 'daily_fill', TencentSyncJob.task_type.is_(None),
                         TencentSyncJob.parent_job_id.is_(None))),
                and_(TencentSyncJob.kind == 'batch', TencentSyncJob.task_type == 'daily_fill'),
            ))
        if task_type:
            stmt=stmt.where(TencentSyncJob.task_type==task_type)
        if status == 'waiting':
            stmt = stmt.where(or_(TencentSyncJob.status.in_(('pending', 'retry_wait')),
                                  and_(TencentSyncJob.status == 'partial_failed', TencentSyncJob.finished_at.is_(None))))
        elif status in ('waiting_daily','waiting_previous'):
            stmt=stmt.where(TencentSyncJob.status=='pending', TencentSyncJob.predecessor_id.is_not(None),
                            or_(previous.status.is_(None),previous.status.not_in(('succeeded','failed'))),
                            TencentSyncJob.task_type==('monthly' if status=='waiting_daily' else 'manual'))
        elif status == 'abnormal':
            stmt = stmt.where(unconfirmed_daily_job())
        elif status:
            if status == 'failed':
                ordinary_failure = and_(TencentSyncJob.status == 'failed', ~func.coalesce(unconfirmed_daily_job(), False))
                stmt = stmt.where(or_(ordinary_failure, and_(
                    TencentSyncJob.status == 'partial_failed', TencentSyncJob.finished_at.is_not(None))))
            else:
                stmt = stmt.where(TencentSyncJob.status == status)
            if status=='pending':
                stmt=stmt.where(or_(TencentSyncJob.predecessor_id.is_(None),previous.status.in_(('succeeded','failed'))))
        total=db.scalar(select(func.count()).select_from(stmt.subquery()))
        rows=db.execute(stmt.order_by(TencentSyncJob.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
        latest_by_job = {}
        if rows:
            latest_numbers = (
                select(TencentSyncAttempt.job_id, func.max(TencentSyncAttempt.attempt_no).label('number'))
                .where(TencentSyncAttempt.job_id.in_([job.id for job, _ in rows]))
                .group_by(TencentSyncAttempt.job_id)
                .subquery()
            )
            attempts = db.scalars(
                select(TencentSyncAttempt)
                .join(latest_numbers, and_(TencentSyncAttempt.job_id == latest_numbers.c.job_id,
                                           TencentSyncAttempt.attempt_no == latest_numbers.c.number))
            )
            latest_by_job = {attempt.job_id: attempt_summary(attempt) for attempt in attempts}
        fill_ids = [job.id for job, _ in rows if job.kind == 'batch' and job.task_type == 'daily_fill']
        batch_starts = dict(db.execute(select(TencentSyncJob.parent_job_id, func.min(TencentSyncAttempt.started_at))
            .join(TencentSyncAttempt, TencentSyncAttempt.job_id == TencentSyncJob.id)
            .where(TencentSyncJob.parent_job_id.in_(fill_ids)).group_by(TencentSyncJob.parent_job_id)).all()) if fill_ids else {}
        data = []
        for job, prior in rows:
            latest = latest_by_job.get(job.id)
            item = {**job_data(job, prior), 'latest_attempt': latest,
                    'latest_started_at': latest['started_at'] if latest else None}
            if job.id in batch_starts:
                item['batch_started_at'] = utc_datetime(batch_starts[job.id])
            data.append(item)
        return {'data': data, 'meta': {'page': page, 'page_size': page_size, 'total': total, 'limit': page_size}}


class ManualMonths(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start_month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    end_month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    idempotency_key: str = Field(min_length=1,max_length=128,strict=True)


class CollectionMonthAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$', strict=True)
    idempotency_key: str = Field(min_length=1, max_length=128, strict=True)


class DailyFillAction(CollectionMonthAction):
    confirmed_dates: list[Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$', strict=True)]] | None = Field(
        default=None, min_length=1, max_length=31,
    )
    expected_publish_billing: bool | None = Field(default=None, strict=True)


def action_config(db, request, account_id, identity):
    epoch = require_dataset(db, lock=True)
    account = require_account(db, account_id, epoch=epoch, lock=True)
    require_actor(db, identity)
    request.state.tencent_target = account.uin
    config = db.scalar(select(TencentSyncConfig).where(
        TencentSyncConfig.account_id == account_id, TencentSyncConfig.business == 'cost',
    ).with_for_update())
    if config is None or config.frequency != 'collection' or config.currency != 'CNY':
        raise TencentError('TENCENT_CONFIG_MISSING', '请先保存数据采集设置', 409)
    return account, config, epoch


def action_key(db, config, epoch, namespace, body):
    key = namespace + ':' + hashlib.sha256(body.idempotency_key.encode()).hexdigest()
    existing = db.scalar(select(TencentSyncJob).where(
        TencentSyncJob.config_id == config.id, TencentSyncJob.dataset_epoch == epoch,
        or_(TencentSyncJob.idempotency_key == key,
            func.json_contains(TencentSyncJob.snapshot['collection_action_keys'], func.json_quote(key)) == 1),
    ).with_for_update())
    if existing and existing.month != body.month:
        raise TencentError('TENCENT_IDEMPOTENCY_CONFLICT', '该请求标识已用于其他账月', 409)
    return key, existing


def check_queue(db, config, count):
    queued = db.scalar(select(func.count()).select_from(TencentSyncJob).where(
        TencentSyncJob.config_id == config.id, TencentSyncJob.kind == 'period',
        TencentSyncJob.status.in_(ACTIVE),
    ))
    if queued + count > effective_policy(config.run_policy)['queue_limit']:
        raise TencentError('TENCENT_COST_QUEUE_FULL', '待处理任务超出队列容量，请等待已有任务完成', 429)


def action_result(db, job, response, *, reused_key=None):
    if reused_key:
        keys = job.snapshot.get('collection_action_keys', [])
        job.snapshot = {**job.snapshot, 'collection_action_keys': [*keys, reused_key]}
    previous = db.get(TencentSyncJob, job.predecessor_id) if job.predecessor_id else None
    location = '/admin/api/tencent/cost-jobs/' + str(job.id)
    response.headers['Location'] = location
    return {'data': {**job_data(job, previous.status if previous else None), 'status_url': location}, 'meta': {}}


@router.post('/accounts/{account_id}/collection-reconciliations', status_code=202, operation_id='tencent_collection_reconcile')
def create_reconciliation(account_id: int, body: CollectionMonthAction, request: Request, response: Response,
    identity=Depends(require_action('tencent.cost.rerun', write=True)), runtime=Depends(get_runtime)):
    now = utcnow()
    with runtime.sessions.begin() as db:
        account, config, epoch = action_config(db, request, account_id, identity)
        key, existing = action_key(db, config, epoch, 'collection:reconcile', body)
        if existing:
            return action_result(db, existing, response)
        if not '1970-01' <= body.month <= eligible(now):
            raise TencentError('TENCENT_MONTH_NOT_ELIGIBLE', '请选择已开放的完整账月', 422)
        period = db.scalar(select(TencentCostPeriod).where(
            TencentCostPeriod.account_id == account_id, TencentCostPeriod.currency == config.currency,
            TencentCostPeriod.period_key == body.month, TencentCostPeriod.granularity == 'month',
        ).with_for_update(read=True))
        if period is None or not complete_basis(period.coverage):
            raise TencentError('TENCENT_PERIOD_NOT_FOUND', '请先采集该月的完整账单', 409)
        active = pending_reconciliation(db, config.id, epoch, body.month)
        if active:
            return action_result(db, active, response, reused_key=key)
        if period.coverage.get('reconciled'):
            raise TencentError('TENCENT_COST_ALREADY_RECONCILED', '该月已核对，请刷新账月数据', 409)
        check_queue(db, config, 1)
        job = new_job(db, account, config, epoch, 'reconcile', body.month, key, now,
                      identity.open_id, request.state.tencent_request_id)
        db.add(ChangeLog(object_type='tencent_job', object_id=str(job.id), source='admin',
                         actor='admin:' + identity.open_id, before_data=None, committed_at=now,
                         after_data={'action':'reconcile', 'month':body.month, 'status':'pending'}))
        job.queue_deadline_at = now + timedelta(seconds=job.snapshot['policy']['queue_deadline_seconds'])
        return action_result(db, job, response)


@router.get('/accounts/{account_id}/cost-calendar/{month}', operation_id='tencent_cost_calendar',
    description='daily_average 为本月有记录日期的日均费用。average_level 按未舍入日均值划分。'
                'pending_confirmation 标记单日费用待确认，此时 total 为空，页面以 0 元提示，仍可补采。'
                'reconciliation_difference 为本月单日费用合计减已核对整月金额。金额以八位小数的元字符串表示。')
def get_calendar(account_id: int, request: Request,
    month: str, identity=Depends(require_action('tencent.cost.read')), runtime=Depends(get_runtime)):
    if len(month) != 7 or not month.isascii() or not month[:4].isdigit() or month[4] != '-' or month[5:] not in {f'{n:02}' for n in range(1, 13)}:
        raise TencentError('TENCENT_MONTH_INVALID', '请选择有效账月', 422)
    with runtime.sessions() as db:
        request.state.tencent_target = readable_account(db, account_id).uin
        return {'data': read_calendar(db, account_id, month, utcnow()), 'meta': {}}


@router.post('/accounts/{account_id}/collection-daily-fills', status_code=202, operation_id='tencent_collection_daily_fill')
def create_daily_fill(account_id: int, body: DailyFillAction, request: Request, response: Response,
    identity=Depends(require_action('tencent.cost.rerun', write=True)), runtime=Depends(get_runtime)):
    now = utcnow()
    with runtime.sessions.begin() as db:
        account, config, epoch = action_config(db, request, account_id, identity)
        key, existing = action_key(db, config, epoch, 'collection:daily-fill', body)
        if existing:
            return action_result(db, existing, response)
        active = db.scalar(select(TencentSyncJob).where(
            TencentSyncJob.config_id == config.id, TencentSyncJob.dataset_epoch == epoch,
            TencentSyncJob.kind == 'batch', TencentSyncJob.task_type == 'daily_fill',
            TencentSyncJob.month == body.month, TencentSyncJob.finished_at.is_(None),
        ).limit(1).with_for_update())
        if active:
            active_dates = set(active.snapshot['missing_daily_dates']) - set(active.snapshot['outside_known_source_window'])
            if ((body.expected_publish_billing is not None
                    and body.expected_publish_billing != active.snapshot.get('publish_billing', False))
                    or (body.confirmed_dates is not None and active_dates != set(body.confirmed_dates))):
                raise TencentError('TENCENT_COST_DAILY_FILL_PENDING', '已有补采范围或用途不同的任务，请等待结束后再补采', 409)
            return action_result(db, active, response, reused_key=key)
        calendar = read_calendar(db, account_id, body.month, now, config.currency)
        dates = calendar['fillable_dates']
        publish_billing = calendar['publish_billing']
        if ((body.expected_publish_billing is not None and body.expected_publish_billing != publish_billing)
                or (body.confirmed_dates is not None and set(dates) - set(body.confirmed_dates))):
            raise TencentError('TENCENT_COST_DAILY_GAPS_CHANGED', '可补采日期或用途已变化，请刷新日历后重新确认', 409)
        if not dates:
            raise TencentError('TENCENT_COST_NO_DAILY_GAPS', '该月暂无可补采的缺失日期', 409)
        check_queue(db, config, len(dates))
        parent = TencentSyncJob(kind='batch', task_type='daily_fill', config_id=config.id,
            account_id=account_id, dataset_epoch=epoch, month=body.month, idempotency_key=key, status='pending',
            request_id=request.state.tencent_request_id, snapshot={
                'request_namespace':'collection-daily-fill-v1', 'execution_identity':'current-admin-allowlist',
                'actor_id':identity.open_id, 'currency':config.currency, 'publish_billing':publish_billing,
                'missing_daily_dates':calendar['fill_gap_dates'],
                'outside_known_source_window':sorted(set(calendar['fill_gap_dates']) - set(dates)),
            })
        db.add(parent)
        db.flush()
        for day in dates:
            child = new_job(db, account, config, epoch, 'daily_fill', day, f'child:{parent.id}:day:{day}',
                            now, identity.open_id, request.state.tencent_request_id,
                            extra={'publish_billing': publish_billing})
            child.parent_job_id = parent.id
            child.queue_deadline_at = now + timedelta(seconds=child.snapshot['policy']['queue_deadline_seconds'])
        db.add(ChangeLog(object_type='tencent_batch', object_id=str(parent.id), source='admin',
                         actor='admin:' + identity.open_id, before_data=None, committed_at=now,
                         after_data={'action':'daily_fill', 'month':body.month, 'dates':dates,
                                     'publish_billing':publish_billing, 'status':'pending'}))
        return action_result(db, parent, response)


@router.post('/accounts/{account_id}/collection-months', status_code=202, operation_id='tencent_collection_months')
def create_manual_months(account_id:int, body:ManualMonths, request:Request,
    identity=Depends(require_action('tencent.cost.rerun',write=True)),runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        epoch=require_dataset(db,lock=True)
        account=require_account(db,account_id,epoch=epoch,lock=True)
        require_actor(db,identity)
        request.state.tencent_target=account.uin
        config=db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id,
                         TencentSyncConfig.business=='cost').with_for_update())
        if not config:
            raise TencentError('TENCENT_CONFIG_MISSING','请先保存采集设置',409)
        jobs=manual_months(db,account,config,epoch,body.start_month,body.end_month,body.idempotency_key,
                          utcnow(),identity.open_id,request.state.tencent_request_id)
        if jobs[0].request_id==request.state.tencent_request_id:
            db.add(ChangeLog(object_type='tencent_job',object_id=str(jobs[0].id),source='admin',
                             actor='admin:'+identity.open_id,before_data=None,committed_at=utcnow(),
                             after_data={'start_month':body.start_month,'end_month':body.end_month,
                                         'task_count':len(jobs),'request_id':request.state.tencent_request_id}))
        previous = None
        data = []
        for job in jobs:
            data.append(job_data(job, previous.status if previous else None))
            previous = job
        return {'data':data,'meta':{'total':len(jobs)}}


@router.get('/accounts/{account_id}/cost-periods/{month}', operation_id='tencent_cost_period_get')
def get_period(account_id: int, month: str, request: Request, identity=Depends(require_action('tencent.cost.read')), runtime=Depends(get_runtime)):
    # 同一REPEATABLE READ事务读取期间、完整产品和覆盖，禁止拆到独立连接。
    with runtime.sessions() as db:
        request.state.tencent_target=readable_account(db, account_id).uin
        row = db.scalar(select(TencentCostPeriod).where(TencentCostPeriod.account_id==account_id, TencentCostPeriod.period_key==month, TencentCostPeriod.currency=='CNY'))
        if row is None and len(month)==7:
            # 保留旧月份 URL：从原始单日费用按同一看板口径聚合，不另存月副本。
            sources=db.scalars(select(TencentCostPeriod).where(TencentCostPeriod.account_id==account_id,
                TencentCostPeriod.month==month,TencentCostPeriod.currency=='CNY',TencentCostPeriod.granularity=='day')
                .order_by(TencentCostPeriod.period_key)).all()
            if sources:
                from .cost_dashboard import DashboardQuery,read_dashboard
                view=read_dashboard(db,account_id,DashboardQuery(start_month=month,end_month=month),now=utcnow())
                summary=view['months'][0]
                return {'data':{'id':'daily:'+month,'month':month,'period_key':month,'granularity':'day',
                    'currency':'CNY','total':summary['total'],
                    'coverage':{**view['basis'],'status':'complete' if summary['coverage_complete'] else 'incomplete',
                        'month':month,'granularity':'day','period_key':month,'aggregation':'query','timezone':'Asia/Shanghai',
                        'currency_source':sources[0].coverage.get('currency_source'),'source_period_count':len(sources),
                        'covered_dates':summary['covered_dates'],'missing_dates':summary['missing_dates']},
                    'covered_dates':summary['covered_dates'],'covered_through':summary['covered_through'],
                    'missing_dates':summary['missing_dates'],'latest_job_id':summary['latest_job_id'],
                    'latest_attempt_id':str(max(p.latest_attempt_id for p in sources)),
                    'items':[{'id':item['key'],'row_no':i+1,'source_name':item['source_name'],
                        'business_code':item['business_code'],'mapping_status':item['mapping_status'],
                        'amount':item['amounts'][month]} for i,item in enumerate(view['products'])]},'meta':{}}
        if row is None: raise TencentError('TENCENT_PERIOD_NOT_FOUND', '该期间尚无费用结果', 404)
        items = db.scalars(select(TencentCostItem).where(TencentCostItem.period_id==row.id).order_by(TencentCostItem.row_no)).all()
        return {'data': {'id':str(row.id),'month':row.month,'period_key':row.period_key,'granularity':row.granularity,'currency':row.currency,'total':format(row.total,'.8f'),
            'coverage':row.coverage, 'latest_job_id':str(row.latest_job_id),'latest_attempt_id':str(row.latest_attempt_id),
            'items':[{'id':str(item.id),'row_no':item.row_no,'source_name':item.source_name,
                'business_code':item.business_code,'mapping_status':item.mapping_status,'amount':format(item.amount,'.8f')} for item in items]}, 'meta': {}}


class CostBatchBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    idempotency_key: str = Field(min_length=1,max_length=112,pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$',strict=True)


@router.post('/accounts/{account_id}/cost-batches',status_code=202,operation_id='tencent_cost_batch_create')
def create_batch(account_id: int,body: CostBatchBody,request: Request,response: Response,
    identity=Depends(require_action('tencent.cost.rerun',write=True)),runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        epoch=require_dataset(db,lock=True)
        account=require_account(db,account_id,epoch=epoch,lock=True)
        require_actor(db,identity)
        request.state.tencent_target=account.uin
        config=db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id,TencentSyncConfig.business=='cost').with_for_update())
        if not config or not config.is_enabled or config.frequency not in {'monthly','daily','weekly'}:
            raise TencentError('TENCENT_MONTHLY_DISABLED','请先启用自动成本配置')
        job,_=accept_batch(db,account,config,epoch,'manual-batch:'+body.idempotency_key,utcnow(),
            actor_id=identity.open_id,execution_identity='current-admin-allowlist',request_id=request.state.tencent_request_id)
        result=job_data(job)
    location='/admin/api/tencent/cost-jobs/'+result['id']
    response.headers['Location']=location
    return {'data':{**result,'status_url':location},'meta':{}}


@router.get('/accounts/{account_id}/cost-history',operation_id='tencent_cost_history_get')
def get_history(account_id:int,request:Request,identity=Depends(require_action('tencent.cost.read')),runtime=Depends(get_runtime)):
    from .cost_history import history_data
    with runtime.sessions() as db:
        account=readable_account(db,account_id);request.state.tencent_target=account.uin
        account._history_epoch=require_dataset(db)
        config=db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id,TencentSyncConfig.business=='cost'))
        return {'data':history_data(db,config,account,utcnow()),'meta':{}}


from .cost_history import RangeBody


@router.post('/accounts/{account_id}/cost-range-preview',operation_id='tencent_cost_range_preview')
def preview_range(account_id:int,body:RangeBody,request:Request,
    identity=Depends(require_action('tencent.cost.rerun',write=True)),runtime=Depends(get_runtime)):
    from .cost_history import range_preview
    with runtime.sessions() as db:
        epoch=require_dataset(db);account=require_account(db,account_id,epoch=epoch);require_actor(db,identity)
        request.state.tencent_target=account.uin
        config=db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id,TencentSyncConfig.business=='cost'))
        if not config or not config.is_enabled:raise TencentError('TENCENT_COST_DISABLED','请先启用有效成本配置')
        return {'data':range_preview(db,account,config,epoch,body,utcnow()),'meta':{}}


@router.post('/accounts/{account_id}/cost-range-batches',status_code=202,operation_id='tencent_cost_range_batch_create')
def create_range_batch(account_id:int,body:RangeBody,request:Request,response:Response,
    identity=Depends(require_action('tencent.cost.rerun',write=True)),runtime=Depends(get_runtime)):
    from .cost_history import accept_range
    with runtime.sessions.begin() as db:
        epoch=require_dataset(db,lock=True);account=require_account(db,account_id,epoch=epoch,lock=True);require_actor(db,identity)
        request.state.tencent_target=account.uin
        config=db.scalar(select(TencentSyncConfig).where(TencentSyncConfig.account_id==account_id,TencentSyncConfig.business=='cost').with_for_update())
        if not config or not config.is_enabled:raise TencentError('TENCENT_COST_DISABLED','请先启用有效成本配置')
        job=accept_range(db,account,config,epoch,body,utcnow(),actor_id=identity.open_id,request_id=request.state.tencent_request_id)
        result=job_data(job)
    location='/admin/api/tencent/cost-jobs/'+result['id'];response.headers['Location']=location
    return {'data':{**result,'status_url':location},'meta':{}}
