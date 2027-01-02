"""独立同步进程，租约隔离与短事务发布。"""
from contextlib import nullcontext
import secrets
import json
import threading
import logging
import time
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_, select
from app.persistence.models import WorkerLease, SyncJob, EventInbox, SystemSetting, DatasetState, Department, Employee, EmployeeDepartment, PendingFact, ChangeLog, SyncStaging
from app.feishu.client import FeishuClient
from app.feishu.initialization_requests import FeishuRequestFailure
from app.feishu.sync_diagnostics import sync_diagnostics
from app.sync.collector import Candidate
from app.persistence.repositories import SqlSyncJobRepository
from app.capabilities.receipts import ReceiptRepository
from app.sync.publisher import Publisher, PublicationChanged
from app.sync.settings import ScheduleService


def utcnow(): return datetime.now(timezone.utc).replace(tzinfo=None)


SAFE_SYNC_ERRORS=frozenset({'FEISHU_API_ERROR','FEISHU_UNAVAILABLE','INVALID_PAGINATION','DEPARTMENT_CYCLE','FEISHU_MEMBERSHIP_UNREADABLE','FEISHU_STATUS_UNREADABLE','FEISHU_PARENT_UNREADABLE','FEISHU_TOKEN_MISSING','FEISHU_DETAIL_MISSING','FEISHU_ID_MISMATCH','SYNC_OBJECT_COUNT_MISMATCH','FEISHU_NAME_UNREADABLE','MOBILE_REQUIRED'})


class Worker:
    def __init__(self, sessions, collector, owner=None, initialization_settings=None):
        self.sessions, self.collector = sessions, collector
        self.owner, self.generation = owner or secrets.token_urlsafe(24), None
        self.jobs, self.publisher = SqlSyncJobRepository(sessions), Publisher(sessions, initialization_settings)
        self.initialization_settings = initialization_settings
        self.current_job = None
        self.initial_coverage_verified=bool(getattr(collector,'coverage_verified',False))

    def acquire(self, now):
        with self.sessions.begin() as db:
            lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
            if lease is None:
                # 迁移首次建表会种入单例；若运维清理误删，启动时安全补回而不丢失业务数据。
                db.add(WorkerLease(id=1, generation=0))
                db.flush()
                lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
            if lease is None: raise RuntimeError('DATABASE_SCHEMA_INCOMPLETE')
            if lease.owner and lease.expires_at and lease.expires_at > now and lease.owner != self.owner:
                return False
            lease.owner, lease.generation, lease.expires_at = self.owner, lease.generation+1, now+timedelta(seconds=120)
            self.generation = lease.generation
            return True

    def renew(self, now):
        with self.sessions.begin() as db:
            lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
            if lease.owner != self.owner or lease.generation != self.generation or not lease.expires_at or lease.expires_at <= now:
                return False
            lease.expires_at = now+timedelta(seconds=120)
            if self.current_job:
                job = db.scalar(select(SyncJob).where(SyncJob.id == self.current_job[0]).with_for_update())
                if job and job.status == 'running' and job.lease_generation == self.current_job[1]: job.lease_expires_at = lease.expires_at
            return True

    def recover(self, now):
        with self.sessions.begin() as db:
            lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
            if lease.owner != self.owner or lease.generation != self.generation: raise ValueError('STALE_LEASE')
            self.jobs._lock_dataset(db)
            for job in db.scalars(select(SyncJob).where(SyncJob.status == 'running', or_(SyncJob.lease_expires_at <= now, SyncJob.lease_expires_at.is_(None))).with_for_update()):
                if job.type == 'initialize':
                    from app.initialization.service import fail_interrupted
                    fail_interrupted(db, job, now)
                else:
                    job.status, job.lease_generation = 'queued', job.lease_generation+1
                    job.lease_expires_at = None

    def step(self):
        now = utcnow()
        if not self.renew(now): raise ValueError('STALE_LEASE')
        self.recover(now)
        ScheduleService(self.sessions).due(now)
        job = self.jobs.claim_next(now, now+timedelta(seconds=120))
        if job:
            if job.type == 'reconcile' and not self._initialization_complete():
                with self.sessions.begin() as db:
                    row = db.get(SyncJob, job.id)
                    if row and row.status == 'running':
                        row.status, row.phase, row.lease_expires_at = 'queued', 'waiting_initialization', None
                return False
            self.current_job = (job.id, job.lease_generation)
            try:
                if job.type == 'initialize':
                    api = self.collector.api
                    context = (api.for_initialization(job.id, self._check_retry_lease)
                               if isinstance(api, FeishuClient) else nullcontext(api))
                    with context as initialization_api:
                        self._initialize(job, initialization_api)
                    return True
                self._refresh_coverage()
                if hasattr(self.collector,'progress'): self.collector.progress=self._progress
                emitted_departments, emitted_employees = set(), set()
                def publish_batch(result):
                    departments = {key: value for key, value in result.departments.items() if key not in emitted_departments}
                    employees = {key: value for key, value in result.employees.items() if key not in emitted_employees}
                    if len(departments) + len(employees) < 50:
                        return
                    self.publisher.publish(Candidate(departments=departments, employees=employees),
                        job.id, job.lease_generation, owner=self.owner, lease_generation=self.generation, final=False)
                    emitted_departments.update(departments)
                    emitted_employees.update(employees)
                if hasattr(self.collector, 'on_batch'): self.collector.on_batch = publish_batch
                root=job.root_department_id if job.type == 'subtree' else None
                previous_departments,previous_users=self._previous_scope(root)
                candidate = self._staged_candidate(job)
                if candidate is None:
                    with sync_diagnostics(job.id, job.attempt, check_lease=self._check_retry_lease,
                                          persist=self._save_diagnostic):
                        candidate = self.collector.collect(root, previous_departments=previous_departments,
                                                           previous_users=previous_users)
                    self._stage_candidate(job.id, candidate)
                with self.sessions() as db:
                    if db.get(SystemSetting,'coverage_invalidated'): candidate.coverage_status='unknown'
                self._progress(phase='publishing', departments_processed=len(candidate.departments),
                    employees_processed=len(candidate.employees), departments_total=len(candidate.departments),
                    employees_total=len(candidate.employees))
                self.publisher.publish(candidate, job.id, job.lease_generation, owner=self.owner, lease_generation=self.generation)
            except Exception as exc:
                self._fail_job(job, exc)
            finally:
                if hasattr(self.collector, 'on_batch'): self.collector.on_batch = None
                if hasattr(self.collector, 'progress'): self.collector.progress = None
                self.current_job = None
            return True
        with self.sessions() as db:
            event = db.scalar(select(EventInbox).where(EventInbox.status == 'queued').order_by(
                EventInbox.received_at, EventInbox.payload['received_precise'].as_string(),
                EventInbox.event_id).limit(1))
        if event:
            with self.sessions() as db:
                state = db.get(DatasetState, 1)
                if state is None or state.initialization_status != 'complete':
                    return False
            try:
                self._refresh_coverage()
                ownership = dict(event_id=event.event_id, owner=self.owner, lease_generation=self.generation)
                revision = self.publisher.publish(None, **ownership)
                if revision is None:
                    return True
                with sync_diagnostics(None, event.attempts + 1,
                                      check_lease=lambda: self._check_retry_lease(event.event_id),
                                      persist=lambda record: self._save_diagnostic(record, event.event_id)):
                    if event.event_type == 'contact.scope.updated_v3':
                        candidate = self.collector.collect()
                    else:
                        candidate = self.collector.event(event.event_type, event.object_id)
                self.publisher.publish(candidate, expected_revision=revision, **ownership)
            except PublicationChanged:
                logging.getLogger(__name__).info('contact.event_retry event_id=%s reason=publication_changed', event.event_id)
                return True  # 事件仍在队列，下次重新核对。
            except Exception:
                self._fail_event(event.event_id)
                logging.getLogger(__name__).warning('contact.event_failed event_id=%s reason=processing_failed', event.event_id)
            return True
        return False

    def _save_diagnostic(self, record, event_id=None):
        # 独立短事务保留失败尝试，排除在组织变更、对象计数和数据版本之外。
        with self.sessions.begin() as db:
            db.add(ChangeLog(object_type='feishu_request', object_id=record['trace_id'],
                             source='worker', actor='sync', job_id=record['job_id'], event_id=event_id,
                             after_data=record, committed_at=utcnow()))

    def _check_retry_lease(self, event_id=None):
        now = utcnow()
        with self.sessions() as db:
            worker = db.get(WorkerLease, 1)
            if (not worker or worker.owner != self.owner or worker.generation != self.generation
                    or not worker.expires_at or worker.expires_at <= now):
                raise ValueError('STALE_LEASE')
            if event_id is not None:
                event = db.get(EventInbox, event_id)
                if not event or event.status != 'queued':
                    raise ValueError('STALE_LEASE')
                return
            job_id, generation = self.current_job
            job = db.get(SyncJob, job_id)
            if (not job or job.status != 'running' or job.lease_generation != generation
                    or not job.lease_expires_at or job.lease_expires_at <= now):
                raise ValueError('STALE_LEASE')

    def _initialize(self, job, api):
        from app.config import get_settings
        from app.initialization.service import InitializationService
        from app.initialization.validation import InitializationCollector, InitializationFailure, validate_definitions
        settings = self.initialization_settings or get_settings()
        service = InitializationService(self.sessions, settings, api)
        flow, mappings = service.execution_context(job.id)
        definitions = validate_definitions([item for page in api.pages('custom_attrs') for item in page.get('items', [])], mappings)
        if definitions != flow.get('definitions'):
            raise InitializationFailure('PREFLIGHT_STALE', '自定义字段定义已变化，请重新开始')
        collector = InitializationCollector(api, mappings, definitions, self._progress)
        candidate = collector.run()
        current_definitions = validate_definitions([item for page in api.pages('custom_attrs') for item in page.get('items', [])], mappings)
        if current_definitions != definitions:
            raise InitializationFailure('PREFLIGHT_STALE', '同步期间自定义字段定义已变化，请重新开始')
        service.execution_context(job.id)
        candidate.initialization_proof = {'flow_id': flow['flow_id'], 'config_fingerprint': flow['config_fingerprint']}
        collector._progress('publishing', candidate)
        self.publisher.publish(candidate, job.id, job.lease_generation, owner=self.owner, lease_generation=self.generation)

    def _initialization_complete(self):
        with self.sessions() as db:
            state = db.get(DatasetState, 1)
            return state is not None and state.initialization_status == 'complete'

    def _stage_candidate(self, job_id, candidate):
        """在发布事务前保存规范化候选，供进程中断后的诊断和恢复使用。"""
        from app.persistence.models import SyncStaging
        with self.sessions.begin() as db:
            for kind, records in [('department', candidate.departments), ('employee', candidate.employees)]:
                for identifier, value in records.items():
                    db.merge(SyncStaging(job_id=job_id, object_type=kind, source_id=identifier, normalized_data=value))
            for kind, identifier in candidate.pending:
                data = {'pending': True, 'reason': candidate.pending_reasons.get((kind, identifier))}
                if (kind, identifier) in candidate.pending_messages:
                    data['message'] = candidate.pending_messages[(kind, identifier)]
                if kind == 'employee' and identifier in candidate.unavailable_mobiles:
                    data['mobile_readability'] = candidate.unavailable_mobiles[identifier]
                if kind == 'employee' and identifier in candidate.unavailable_emails:
                    data['enterprise_email_readability'] = candidate.unavailable_emails[identifier]
                if kind == 'employee' and identifier in candidate.unavailable_seats:
                    data['seat_readability'] = candidate.unavailable_seats[identifier]
                db.merge(SyncStaging(job_id=job_id, object_type=kind, source_id=identifier, normalized_data=data))

    def _staged_candidate(self, job):
        """恢复已有规范化候选；没有完整检查点时返回 None 触发重新采集。"""
        with self.sessions() as db:
            rows = list(db.scalars(select(SyncStaging).where(SyncStaging.job_id == job.id)))
        if not rows:
            return None
        result = Candidate(full=job.type != 'subtree')
        for row in rows:
            if row.normalized_data.get('pending') is True:
                result.pending.append((row.object_type, row.source_id))
                if row.object_type == 'employee' and row.normalized_data.get('mobile_readability') in ('unreadable', 'not_collected'):
                    result.unavailable_mobiles[row.source_id] = row.normalized_data['mobile_readability']
                if row.object_type == 'employee' and 'enterprise_email_readability' in row.normalized_data:
                    result.unavailable_emails[row.source_id] = row.normalized_data['enterprise_email_readability']
                if row.object_type == 'employee' and 'seat_readability' in row.normalized_data:
                    result.unavailable_seats[row.source_id] = row.normalized_data['seat_readability']
                if row.normalized_data.get('reason'):
                    result.pending_reasons[(row.object_type, row.source_id)] = row.normalized_data['reason']
                if row.normalized_data.get('message'):
                    result.pending_messages[(row.object_type, row.source_id)] = row.normalized_data['message']
            elif row.object_type == 'department':
                department = dict(row.normalized_data)
                if 'is_virtual_root' in department:
                    department.setdefault('is_root', department.pop('is_virtual_root'))
                result.departments[row.source_id] = department
            elif row.object_type == 'employee':
                result.employees[row.source_id] = row.normalized_data
        return result

    def _refresh_coverage(self):
        from app.sync.coverage import CoverageService
        if hasattr(self.collector,'coverage_verified'):
            self.collector.coverage_verified=CoverageService(self.sessions).verified(self.initial_coverage_verified)
        if hasattr(self.collector, 'custom_mappings'):
            from app.feishu.binding import custom_attrs
            self.collector.custom_mappings = custom_attrs(self.sessions)
            self.collector.employee_type_options = set((self.collector.custom_mappings.get('employee_type_options') or {}).keys())

    def _previous_scope(self,root):
        with self.sessions() as db:
            departments=list(db.scalars(select(Department)))
            if root is None:
                pending=list(db.scalars(select(PendingFact)))
                return {d.id for d in departments}|{p.source_id for p in pending if p.object_type=='department'},set(db.scalars(select(Employee.id)))|{p.source_id for p in pending if p.object_type=='employee'}
            ids={root}
            while True:
                children={d.id for d in departments if d.parent_id in ids}-ids
                if not children: break
                ids.update(children)
            users=set(db.scalars(select(EmployeeDepartment.employee_id).where(EmployeeDepartment.department_id.in_(ids))))
            return ids,users

    def _progress(self,**value):
        now=utcnow()
        with self.sessions.begin() as db:
            lease=db.scalar(select(WorkerLease).where(WorkerLease.id==1).with_for_update())
            if lease.owner!=self.owner or lease.generation!=self.generation or lease.expires_at<=now: raise ValueError('STALE_LEASE')
            if not self.current_job: return
            row=db.scalar(select(SyncJob).where(SyncJob.id==self.current_job[0]).with_for_update())
            if row.status!='running' or row.lease_generation!=self.current_job[1]: raise ValueError('STALE_LEASE')
            row.phase=value['phase']
            value['observed_at'] = now.replace(tzinfo=timezone.utc).isoformat()
            db.merge(SystemSetting(setting_key='job_progress:'+row.id,value=json.dumps(value)))

    def _fail_event(self,event_id):
        now=utcnow()
        with self.sessions.begin() as db:
            lease=db.scalar(select(WorkerLease).where(WorkerLease.id==1).with_for_update())
            if not lease or lease.owner!=self.owner or lease.generation!=self.generation or not lease.expires_at or lease.expires_at<=now: return
            row=db.scalar(select(EventInbox).where(EventInbox.event_id==event_id).with_for_update())
            if not row or row.status!='queued': return
            row.attempts+=1
            row.status='failed'
            row.payload={**row.payload,'error_code':'EVENT_PROCESSING_FAILED'}

    def _fail_job(self, claimed, exc):
        now = utcnow()
        with self.sessions.begin() as db:
            lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
            if lease.owner != self.owner or lease.generation != self.generation or lease.expires_at <= now: return
            # 与 Publisher 一致：WorkerLease → DatasetState → job → receipt。
            self.jobs._lock_dataset(db)
            row = db.scalar(select(SyncJob).where(SyncJob.id == claimed.id).with_for_update())
            if row.status != 'running' or row.lease_generation != claimed.lease_generation: return
            from app.initialization.validation import InitializationFailure
            failure = isinstance(exc, InitializationFailure)
            row.error_code = exc.code if failure else str(exc) if str(exc) in SAFE_SYNC_ERRORS else 'SYNC_FAILED'
            row.error_detail = exc.message if failure else '飞书读取或后台处理失败，请检查连接和权限后重来' if row.type == 'initialize' else None
            if row.type == 'initialize' and isinstance(exc, FeishuRequestFailure):
                progress_row = db.get(SystemSetting, 'job_progress:' + row.id)
                progress = json.loads(progress_row.value) if progress_row else {}
                departments = progress.get('departments_processed', 0)
                employees = progress.get('employees_processed', 0)
                row.error_code = str(exc)
                row.error_detail = exc.summary(departments, employees)
                logging.getLogger(__name__).error('initialization.request_failed %s', json.dumps({
                    **exc.fields, 'phase': row.phase, 'departments_processed': departments,
                    'employees_processed': employees, 'error_code': row.error_code,
                }))
            row.phase = 'collection_failed'
            row.status = 'queued' if row.type != 'initialize' and row.attempt < 5 else 'failed'
            if row.status == 'queued':
                row.retry_count = (row.retry_count or 0) + 1
            row.lease_expires_at = now+timedelta(seconds=min(900, 15 * 2 ** row.attempt)) if row.status == 'queued' else None
            row.attempt += 1 if row.status == 'queued' else 0
            db.add(ChangeLog(object_type='sync_job', object_id=row.id, source='worker', actor=self.owner, job_id=row.id, before_data={'status': 'running'}, after_data={'status': row.status, 'error_code': row.error_code, 'attempt': row.attempt}, committed_at=now))
            if row.status == 'failed':
                row.finished_at = now
                ReceiptRepository().finalize_job_in_session(db, row, now)
                if row.type == 'initialize':
                    from app.initialization.service import load_flow, save_flow
                    from app.persistence.models import SyncJobDetail
                    flow = load_flow(db)
                    if flow.get('job_id') == row.id:
                        issues = exc.issues if failure else []
                        flow.update(phase='failed', last_error={'code': row.error_code, 'message': row.error_detail, 'issues': issues})
                        save_flow(db, flow)
                        for issue in issues:
                            db.add(SyncJobDetail(job_id=row.id, object_type=issue.get('object_type', 'employee'),
                                                 object_id=issue.get('object_id', '') or 'unknown', status='failed',
                                                 error_code=row.error_code, error_message=issue['message'], attempt=1, finished_at=now))


def main():
    from app.config import get_settings
    from app.dependencies import get_runtime
    from app.feishu.client import FeishuClient
    from app.sync.collector import Collector
    settings, runtime = get_settings(), get_runtime()
    if not runtime or not settings.feishu_app_id or not settings.feishu_app_secret or not settings.feishu_tenant_key:
        raise SystemExit('同步未配置：需要数据库、会话密钥、飞书应用与租户配置')
    from app.feishu.binding import bind_connection
    bind_connection(runtime.sessions,settings.feishu_app_id,settings.feishu_tenant_key)
    verified = bool(settings.coverage_all_members_verified and settings.coverage_departmentless_verified and settings.coverage_acceptance_reference.strip())
    from app.feishu.binding import custom_attrs
    mappings = custom_attrs(runtime.sessions)
    worker = Worker(runtime.sessions, Collector(FeishuClient.from_settings(settings, runtime.sessions), verified, custom_mappings=mappings, employee_type_options=set((mappings.get('employee_type_options') or {}).keys())))
    stop = threading.Event()
    while not worker.acquire(utcnow()): time.sleep(5)
    worker.recover(utcnow())
    def heartbeat():
        while not stop.wait(30):
            try:
                if not worker.renew(utcnow()): stop.set()
            except Exception: stop.set()
    thread=threading.Thread(target=heartbeat, daemon=True); thread.start()
    try:
        while not stop.is_set():
            if not worker.step(): stop.wait(2)
    except KeyboardInterrupt: pass
    finally:
        stop.set(); thread.join(timeout=5)


if __name__ == '__main__': main()
