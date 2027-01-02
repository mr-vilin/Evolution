import uuid
import json
import logging
from datetime import datetime, timezone
from sqlalchemy import delete, select, func
from app.persistence.models import DatasetState, Department, Employee, EmployeeDepartment, SyncJob, SyncJobDetail, SyncStaging, ChangeLog, EventInbox, SystemSetting, WorkerLease, PendingFact, LoginIdentity, AdminSession
from app.persistence.deletion import delete_checked
from app.directory.departures import capture_departures
from app.stores.service import StoreAdminService
from app.capabilities.receipts import ReceiptRepository
from app.sync.collector import object_error_message
from app.sync.event_publication import event_update, milliseconds, preserve_detail_fields, remember_event


class PublicationChanged(Exception):
    """回查期间已有新发布，重新采集。"""


class Publisher:
    def __init__(self, sessions, initialization_settings=None):
        self.sessions, self.initialization_settings = sessions, initialization_settings
        from app.config import get_settings
        settings = initialization_settings or get_settings()
        self.detail_fields = {field.strip() for field in settings.feishu_event_detail_fields.split(',') if field.strip()}

    def publish(self, candidate, job_id=None, generation=None, event_id=None, owner=None, lease_generation=None, *, final=True, expected_revision=None):
        if not final and (candidate.full or event_id or not job_id):
            raise ValueError('INVALID_PARTIAL_PUBLICATION')
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.sessions.begin() as db:
            if owner:
                lease = db.scalar(select(WorkerLease).where(WorkerLease.id == 1).with_for_update())
                if not lease or lease.owner != owner or lease.generation != lease_generation or not lease.expires_at or lease.expires_at <= now:
                    raise ValueError('STALE_LEASE')
            state = db.scalar(select(DatasetState).where(DatasetState.id == 1).with_for_update())
            if state is None: raise RuntimeError('DATABASE_SCHEMA_INCOMPLETE')
            direct = None
            event = None
            if event_id:
                event = db.scalar(select(EventInbox).where(EventInbox.event_id == event_id).with_for_update())
                if not event or event.status != 'queued' or state.initialization_status != 'complete':
                    return
                revision = db.get(SystemSetting, 'contact_publication_revision')
                token = (state.dataset_epoch, state.data_version, revision.value if revision else None)
                if expected_revision is not None and token != expected_revision:
                    raise PublicationChanged
                if candidate is None:
                    if '*' not in self.detail_fields and self.detail_fields.isdisjoint(event.payload.get('changed_fields', [])):
                        direct = event_update(db, event, state, now)
                    if direct is None:
                        return token
                    candidate = direct.candidate
            first_initialization = candidate.full and state.dataset_epoch == 'pending' and state.initialization_status == 'pending'
            job = db.scalar(select(SyncJob).where(SyncJob.id == job_id).with_for_update()) if job_id else None
            if job_id and (not job or job.status != 'running' or job.lease_generation != generation or not job.lease_expires_at or job.lease_expires_at <= now):
                raise ValueError('STALE_LEASE')
            initializing = state.initialization_status != 'complete'
            if initializing:
                from app.config import get_settings
                from app.initialization.service import load_flow, fingerprint, custom_attrs_in_session
                from app.initialization.validation import InitializationFailure, validate_candidate
                flow = load_flow(db)
                proof = candidate.initialization_proof or {}
                if (not job or job.type != 'initialize' or flow.get('job_id') != job_id or flow.get('phase') != 'running'
                        or proof.get('flow_id') != flow.get('flow_id') or not proof.get('flow_id')
                        or proof.get('config_fingerprint') != flow.get('config_fingerprint')
                        or flow.get('config_fingerprint') != fingerprint(self.initialization_settings or get_settings(), custom_attrs_in_session(db))
                        or db.get(SystemSetting, 'coverage_invalidated')):
                    raise InitializationFailure('INITIALIZATION_WIZARD_REQUIRED', '缺少有效预检或当前初始化流程已失效')
                validate_candidate(candidate)
            from app.sync.change_records import executor_name
            db.info['organization_change_context'] = {
                'publication_id': uuid.uuid4().hex,
                'event_id': event_id,
                'sync_source': job.type if job else 'event' if event_id else None,
                'executor_name': executor_name(db, job.requested_by) if job else '系统',
            }
            if event and not direct:
                preserve_detail_fields(db, event, candidate)
            collected_employees = candidate.employees
            candidate=self._defer_unresolved(db,candidate,now)
            if initializing:
                validate_candidate(candidate)
            if job and final:
                object_keys = ({('department', key) for key in candidate.departments}
                               | {('employee', key) for key in candidate.employees}
                               | set(candidate.pending))
                # 包含本次尝试中早先批次已处理的对象。
                object_keys.update(db.execute(select(SyncJobDetail.object_type, SyncJobDetail.object_id).where(
                    SyncJobDetail.job_id == job_id, SyncJobDetail.attempt == job.attempt)).all())
                job.total_count = len(object_keys)
            if job and final:
                for kind, records in [('department', candidate.departments), ('employee', candidate.employees)]:
                    for identifier, value in records.items():
                        db.merge(SyncStaging(job_id=job_id, object_type=kind, source_id=identifier, normalized_data=value))
            changes = 0
            # 同批部门更名、停用或成员资料覆盖前，保存本次任职的最后状态。
            capture_departures(db, candidate.employees, direct, job_id, now)
            if direct and direct.fields:
                if direct.deactivate and direct.model is Employee:
                    value = {**direct.fields, 'feishu_user_id': event.object_id,
                             'sync_quality': db.get(Employee, event.object_id).sync_quality}
                    changes += self._publish_inactive_lifecycle(db, value, None, now)
                else:
                    changes += self._upsert(db, direct.model, direct.fields, direct.kind, None, now)
                    if direct.deactivate:
                        changes += self._end_department_memberships(db, event.object_id, None, now)
            # 未解析事实只保存在 org_pending_fact；已有事实仅降质量。
            for kind, identifier in candidate.pending:
                model = Department if kind == 'department' else Employee
                row = db.get(model, identifier)
                reason = candidate.pending_reasons.get((kind, identifier), 'PENDING_VERIFICATION')
                message = object_error_message(kind, reason, candidate.pending_messages.get((kind, identifier)))
                self._record_detail(db, job_id, kind, identifier, getattr(row, 'name', None), 'failed', now, reason, message)
                if row is not None and row.sync_quality != 'pending_verification':
                    self._log(db, kind, identifier, {'sync_quality': row.sync_quality}, {'sync_quality': 'pending_verification'}, job_id, now)
                    row.sync_quality = 'pending_verification'; changes += 1
            # 关系待核实会暂缓发布整个人员；已观察到的号码不可见仍须立即生效。
            unavailable = dict(candidate.unavailable_mobiles)
            for key in collected_employees.keys() - candidate.employees.keys():
                unavailable[key] = (collected_employees[key].get('field_readability') or {}).get('mobile')
            for key in unavailable.keys() - candidate.employees.keys():
                readability = unavailable[key]
                if readability in ('unreadable', 'not_collected'):
                    row = db.get(Employee, key)
                    if row and (row.mobile is not None or (row.field_readability or {}).get('mobile') != readability):
                        changes += self._upsert(db, Employee, {
                            'id': key, 'mobile': None,
                            'field_readability': {**(row.field_readability or {}), 'mobile': readability},
                        }, 'employee', job_id, now)
            # 可信详情已确认缺失、不可读或为空时，即使人员待核实也撤下旧值。请求失败不处理。
            unavailable_emails = dict(candidate.unavailable_emails)
            unavailable_seats = dict(candidate.unavailable_seats)
            for key in collected_employees.keys() - candidate.employees.keys():
                facts = collected_employees[key]
                states = facts.get('field_readability') or {}
                if facts.get('email') is None and 'enterprise_email' in states:
                    unavailable_emails[key] = states['enterprise_email']
                if not facts.get('seat_names') and 'seat_names' in states:
                    unavailable_seats[key] = states['seat_names']
            for key in (unavailable_emails.keys() | unavailable_seats.keys()) - candidate.employees.keys():
                row = db.get(Employee, key)
                if row is None:
                    continue
                readability = dict(row.field_readability or {})
                cleared = {}
                if key in unavailable_emails:
                    readability.pop('email', None)
                    readability['enterprise_email'] = unavailable_emails[key]
                    cleared['email'] = None
                if key in unavailable_seats:
                    readability['seat_names'] = unavailable_seats[key]
                    cleared['seat_names'] = [] if unavailable_seats[key] == 'readable' else None
                if row.field_readability != readability or any(getattr(row, k) != v for k, v in cleared.items()):
                    changes += self._upsert(db, Employee, {
                        'id': key, **cleared, 'field_readability': readability,
                    }, 'employee', job_id, now)
            remaining = dict(candidate.departments)
            while remaining:
                ready = sorted(key for key, value in remaining.items() if not value['parent_id'] or value['parent_id'] not in remaining)
                if not ready: raise RuntimeError('DEPARTMENT_CYCLE')
                for key in ready:
                    value=remaining.pop(key)
                    if value.get('lifecycle_only'):
                        changes+=self._upsert(db,Department,{'id':key,'status':'inactive','sync_quality':'pending_verification'},'department',job_id,now)
                    else:
                        changes += self._upsert(db, Department, value, 'department', job_id, now)
                    if value['status']=='inactive':changes+=self._end_department_memberships(db,key,job_id,now)
                db.flush()
            parents={row.id:row.parent_id for row in db.scalars(select(Department))}
            for identifier in parents:
                visited=set()
                current=identifier
                while current is not None:
                    if current in visited: raise RuntimeError('DEPARTMENT_CYCLE')
                    visited.add(current)
                    current=parents.get(current)
            for key, value in candidate.employees.items():
                if value.get('lifecycle_only'):
                    changes+=self._publish_inactive_lifecycle(db,value,job_id,now)
                    continue
                fields = {k: v for k, v in value.items() if k not in {'department_ids', 'quality_issues'}}
                changes += self._upsert(db, Employee, fields, 'employee', job_id, now)
                db.flush()
                if value['status']=='inactive': self._revoke_employee_sessions(db,value['feishu_user_id'],job_id,now)
                before = {(r.department_id, r.is_primary, r.is_active) for r in db.scalars(select(EmployeeDepartment).where(EmployeeDepartment.employee_id == key))}
                after = {(d, d == value['primary_department_id'], value['status'] == 'active' and db.get(Department,d).status=='active') for d in value['department_ids']}
                if before != after:
                    db.execute(delete(EmployeeDepartment).where(EmployeeDepartment.employee_id == key))
                    for department, primary, active in after:
                        db.add(EmployeeDepartment(employee_id=key, department_id=department, is_primary=primary, is_active=active))
                    self._log(db, 'membership', key, {'relations': sorted(before)}, {'relations': sorted(after)}, job_id, now)
                    changes += 1
            # 部分事实可提交，但最终对象存在必填异常时，其唯一结果仍为失败。
            for kind, identifier in candidate.pending:
                model = Department if kind == 'department' else Employee
                row = db.get(model, identifier)
                reason = candidate.pending_reasons.get((kind, identifier), 'PENDING_VERIFICATION')
                message = object_error_message(kind, reason, candidate.pending_messages.get((kind, identifier)))
                self._record_detail(db, job_id, kind, identifier, getattr(row, 'name', None), 'failed', now, reason, message)
                if row is not None and row.sync_quality != 'pending_verification':
                    self._log(db, kind, identifier, {'sync_quality': row.sync_quality}, {'sync_quality': 'pending_verification'}, job_id, now)
                    row.sync_quality = 'pending_verification'
                    changes += 1
            if candidate.full:
                # 缺席只降质量，保留状态、姓名与所有关系。
                for model, records, kind in [(Department, candidate.departments, 'department'), (Employee, candidate.employees, 'employee')]:
                    for row in db.scalars(select(model)):
                        if row.id not in records and row.sync_quality != 'pending_verification':
                            self._log(db, kind, row.id, {'sync_quality': row.sync_quality}, {'sync_quality': 'pending_verification'}, job_id, now)
                            row.sync_quality = 'pending_verification'; changes += 1
                state.last_full_sync_at = now
                state.coverage_status = candidate.coverage_status
                if candidate.pending: state.coverage_status='incomplete'
                if db.get(SystemSetting,'coverage_invalidated'): state.coverage_status='unknown'
                acceptance=db.get(SystemSetting,'coverage_acceptance')
                if acceptance:
                    accepted_at=json.loads(acceptance.value)['updated_at']
                    if not candidate.collection_started_at or datetime.fromisoformat(candidate.collection_started_at)<datetime.fromisoformat(accepted_at):
                        state.coverage_status='unknown'
                state.initialization_status = 'complete'
                if state.dataset_epoch == 'pending': state.dataset_epoch = uuid.uuid4().hex
                if initializing:
                    from app.initialization.service import save_flow
                    flow.update(phase='complete', completed_at=now.isoformat(),
                                counts={'departments': sum(not d.get('is_root') for d in candidate.departments.values()), 'employees': len(candidate.employees)})
                    flow.pop('samples', None)
                    save_flow(db, flow)
                    db.add(ChangeLog(object_type='initialization', object_id=flow['flow_id'], source='worker', actor=owner,
                                     job_id=job_id, before_data={'status': 'pending'}, after_data={'status': 'complete', 'counts': flow['counts']}, committed_at=now))
            if changes:
                db.flush()
                StoreAdminService._rebuild_projection(db)
                state.data_version += 1
            if job:
                job.result_revision += 1
                job.success_count = db.scalar(select(func.count()).select_from(SyncJobDetail).where(SyncJobDetail.job_id == job_id, SyncJobDetail.attempt == job.attempt, SyncJobDetail.status == 'succeeded')) or 0
                job.failure_count = db.scalar(select(func.count()).select_from(SyncJobDetail).where(SyncJobDetail.job_id == job_id, SyncJobDetail.attempt == job.attempt, SyncJobDetail.status == 'failed')) or 0
                if final:
                    if job.success_count + job.failure_count != job.total_count:
                        raise RuntimeError('SYNC_OBJECT_COUNT_MISMATCH')
                    job.status, job.phase, job.lease_expires_at, job.finished_at = 'succeeded', 'published', None, now
                    job.error_code = job.error_detail = None
                    delete_checked(db, SyncStaging, SyncStaging.job_id == job_id)
                    # 分批已提交的变更也计入最终回执。
                    changed_count = db.scalar(select(func.count()).select_from(ChangeLog).where(
                        ChangeLog.job_id == job_id, ChangeLog.source == 'feishu')) or 0
                    ReceiptRepository().finalize_job_in_session(db, job, now, changed_count=changed_count, allow_initial_epoch_transition=first_initialization)
            db.merge(SystemSetting(setting_key='contact_publication_revision',
                                   value=db.info['organization_change_context']['publication_id']))
            if candidate.full:
                db.merge(SystemSetting(setting_key='contact_last_snapshot_ms', value=str(milliseconds(now))))
            elif not direct:
                for kind, records in [('employee', candidate.employees), ('department', candidate.departments)]:
                    for identifier in records:
                        remember_event(db, kind, identifier, milliseconds(now))
                for kind, identifier in candidate.pending:
                    remember_event(db, kind, identifier, milliseconds(now))
            if event:
                event.status = 'failed' if candidate.pending else 'succeeded'
                event.attempts += 1
                method = 'event' if direct else 'reconcile' if candidate.full else 'detail'
                event.payload = {**event.payload, 'processing': {'method': method,
                    'committed_at': now.isoformat() + 'Z' if changes else None}}
                if direct:
                    remember_event(db, direct.kind, event.object_id, direct.stamp, event.event_id)
                if candidate.pending: event.payload={**event.payload,'error_code':'PENDING_VERIFICATION'}
                db.merge(SystemSetting(setting_key='last_event_processed_at', value=now.isoformat()+'+00:00'))
                result_status = event.status
        if event_id:
            logging.getLogger(__name__).info('contact.event_processed event_id=%s result=%s method=%s reason=%s',
                event_id, result_status, method, 'pending_verification' if candidate.pending else 'verified')

    @staticmethod
    def _defer_unresolved(db,candidate,now):
        from dataclasses import replace
        known=set(db.scalars(select(Department.id)))
        departments=dict(candidate.departments)
        employees=dict(candidate.employees)
        pending=set(candidate.pending)
        deferred={}
        reasons=dict(candidate.pending_reasons)
        # 父引用缺失时递归延后依赖它的部门；已有部门保留原父引用。
        while True:
            available=known|set(departments)
            blocked={key for key,value in departments.items() if value.get('parent_unreadable') or value['parent_id'] and value['parent_id'] not in available}
            if not blocked: break
            for key in blocked:
                value=departments.pop(key)
                deferred[('department',key)]=value
                pending.add(('department',key))
                reasons[('department',key)] = 'PARENT_DEPARTMENT_UNREADABLE'
                if value['parent_id']:pending.add(('department',value['parent_id']))
                if value['status']=='inactive' and key in known:
                    existing=db.get(Department,key)
                    departments[key]={'id':key,'parent_id':existing.parent_id,'status':'inactive','lifecycle_only':True}
        available=known|set(departments)
        for key,value in list(employees.items()):
            value = dict(value)
            issues = value.pop('quality_issues', [])
            optional_issues = value.pop('optional_field_issues', [])
            old = db.get(Employee, key)
            if old is not None:
                for field in optional_issues:
                    value[field] = getattr(old, field)
            employees[key] = value
            if issues:
                pending.add(('employee', key))
                reasons[('employee', key)] = ','.join(issues)
                deferred[('employee', key)] = dict(value)
                if 'PRIMARY_DEPARTMENT_INVALID' in issues and old is not None and value['status'] == 'active':
                    value['department_ids'] = list(db.scalars(select(EmployeeDepartment.department_id).where(
                        EmployeeDepartment.employee_id == key, EmployeeDepartment.is_active.is_(True))))
                    value['primary_department_id'] = old.primary_department_id
            if value['department_ids'] is None:
                from app.sync.collector import department_relation_exempt
                if department_relation_exempt(value):
                    if value['status'] == 'inactive':
                        employees[key] = {**value, 'lifecycle_only': True}
                        continue
                    old = db.get(Employee, key)
                    value['department_ids'] = list(db.scalars(select(EmployeeDepartment.department_id).where(
                        EmployeeDepartment.employee_id == key, EmployeeDepartment.is_active.is_(True)))) if old else []
                    value['primary_department_id'] = old.primary_department_id if old else None
            references=set(value['department_ids'] or [])
            if value['primary_department_id']: references.add(value['primary_department_id'])
            if value['department_ids'] is None or references-available:
                deferred[('employee',key)]=value
                if value['status']=='inactive':
                    employees[key]={**value,'lifecycle_only':True,'sync_quality':'pending_verification'}
                else:
                    employees.pop(key)
                pending.add(('employee',key))
                reasons.setdefault(('employee',key), 'DEPARTMENT_RELATION_UNREADABLE')
                pending.update(('department',identifier) for identifier in references-available)
        for kind,identifier in pending:
            previous=db.get(PendingFact,(kind,identifier))
            value=deferred.get((kind,identifier),previous.normalized_data if previous else {})
            db.merge(PendingFact(object_type=kind,source_id=identifier,normalized_data=value,error_code=reasons.get((kind,identifier),'PENDING_VERIFICATION'),updated_at=now))
        for kind,records in [('department',departments),('employee',employees)]:
            for identifier in records:
                if (kind,identifier) not in pending:
                    delete_checked(db, PendingFact, PendingFact.object_type == kind, PendingFact.source_id == identifier)
        return replace(candidate,departments=departments,employees=employees,pending=sorted(pending),pending_reasons=reasons)

    def _end_department_memberships(self,db,department_id,job_id,now):
        relations=list(db.scalars(select(EmployeeDepartment).where(EmployeeDepartment.department_id==department_id,EmployeeDepartment.is_active.is_(True))))
        for relation in relations:
            memberships = list(db.scalars(select(EmployeeDepartment).where(
                EmployeeDepartment.employee_id == relation.employee_id)))
            before = sorted((row.department_id, row.is_primary, row.is_active) for row in memberships)
            relation.is_active = False
            after = sorted((row.department_id, row.is_primary, row.is_active) for row in memberships)
            self._log(db, 'membership', relation.employee_id, {'relations': before}, {'relations': after}, job_id, now)
        return len(relations)

    def _publish_inactive_lifecycle(self,db,value,job_id,now):
        """可信离职独立生效；未解析的新关系仍隔离，历史资料不覆盖。"""
        row=db.get(Employee,value['id'])
        if row is None:
            fields={k:v for k,v in value.items() if k not in {'department_ids','lifecycle_only'}}
            fields['primary_department_id']=None
        else:
            fields={'id':row.id,'status':'inactive'}
            # 关系未解析不阻止保留本轮已读取的账号事实；不覆盖历史部门资料。
            fields.update({key: value[key] for key in (
                'mobile', 'email', 'seat_names', 'avatar_url', 'join_time', 'field_readability', 'is_frozen', 'is_resigned', 'is_activated', 'is_exited', 'is_unjoin'
            ) if key in value})
        fields['sync_quality']=value.get('sync_quality', 'pending_verification')
        changes=self._upsert(db,Employee,fields,'employee',job_id,now)
        db.flush()
        relations=list(db.scalars(select(EmployeeDepartment).where(EmployeeDepartment.employee_id==value['id'])))
        before=sorted((r.department_id,r.is_primary,r.is_active) for r in relations)
        changed=any(r.is_active for r in relations)
        for relation in relations: relation.is_active=False
        if changed:
            after=sorted((r.department_id,r.is_primary,False) for r in relations)
            self._log(db,'membership',value['id'],{'relations':before},{'relations':after},job_id,now)
            changes+=1
        self._revoke_employee_sessions(db,value['feishu_user_id'],job_id,now)
        return changes

    @staticmethod
    def _revoke_employee_sessions(db,user_id,job_id,now):
        identities=list(db.scalars(select(LoginIdentity).where(LoginIdentity.user_id==user_id).with_for_update()))
        for identity in identities:
            sessions=list(db.scalars(select(AdminSession).where(AdminSession.open_id==identity.open_id,AdminSession.revoked_at.is_(None)).with_for_update()))
            for session in sessions: session.revoked_at=now
            if sessions:
                db.add(ChangeLog(object_type='security',object_id=identity.open_id,source='feishu',actor='sync',job_id=job_id,before_data={'active_sessions':len(sessions)},after_data={'error_code':'EMPLOYEE_INACTIVE','active_sessions':0},committed_at=now))

    def _upsert(self, db, model, value, kind, job_id, now):
        row = db.get(model, value['id'])
        if model is Department:
            value = {key: item for key, item in value.items() if key != 'sort_order'}
            if 'parent_id' in value and (row is None or row.parent_id != value['parent_id']):
                maximum = db.scalar(select(func.max(Department.sort_order)).where(
                    Department.parent_id == value['parent_id'], Department.id != value['id']))
                value['sort_order'] = maximum + 1 if maximum is not None else 0
        before = {key: getattr(row, key) for key in value} if row else None
        if before == value:
            row.last_sync_at = now
            self._record_detail(db, job_id, kind, value['id'], row.name, 'succeeded', now)
            return 0
        if row is None:
            row = model(**value); db.add(row)
        else:
            for key, item in value.items(): setattr(row, key, item)
        row.last_sync_at = now
        change = self._log(db, kind, value['id'], before, value, job_id, now)
        db.flush()
        self._record_detail(db, job_id, kind, value['id'], row.name, 'succeeded', now, change_log_id=change.id)
        return 1

    @staticmethod
    def _record_detail(db, job_id, kind, identifier, name, status, now, error_code=None, error_message=None, change_log_id=None):
        if not job_id:
            return
        detail = db.scalar(select(SyncJobDetail).where(SyncJobDetail.job_id == job_id, SyncJobDetail.object_type == kind, SyncJobDetail.object_id == identifier).with_for_update())
        attempt = db.get(SyncJob, job_id).attempt
        if detail is None:
            detail = SyncJobDetail(job_id=job_id, object_type=kind, object_id=identifier, object_name=name, status=status, attempt=attempt)
            db.add(detail)
        else:
            detail.attempt = attempt
            detail.status = status
            detail.object_name = name or detail.object_name
        detail.error_code, detail.error_message = error_code, error_message
        detail.started_at = detail.started_at or now
        detail.finished_at = now
        if change_log_id is not None:
            detail.change_log_id = change_log_id

    @staticmethod
    def _log(db, kind, identifier, before, after, job_id, now):
        model = Department if kind == 'department' else Employee
        name = (after or {}).get('name') or (before or {}).get('name')
        if not name:
            row = db.get(model, identifier)
            name = row.name if row else None
        change = ChangeLog(object_type=kind, object_id=identifier, source='feishu', actor='sync',
                           job_id=job_id, before_data=before, after_data=after, committed_at=now,
                           object_name=name, **db.info.get('organization_change_context', {}))
        db.add(change)
        return change
