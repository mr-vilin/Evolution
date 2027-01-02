from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update

from app.dependencies import Runtime, get_admin_identity, get_runtime, require_admin_write
from app.persistence.models import AdminAllowlist, AdminSession, ApiClient, ChangeLog, StoreProfile, SyncJob, SyncJobDetail
from app.stores.domain import UNSET, InvalidStoreChanges, StorePatch
from app.stores.service import StoreAdminService
from app.directory.mobile_visibility import employees_without_visible_mobile, hide_mobile, protect_employee_history
from app.web import utc_datetime
from app.config import get_settings
from app.admin.change_labels import field_labels, router as change_labels_router
from app.admin.organization import router as organization_router


router = APIRouter(prefix="/admin/api")
router.include_router(organization_router)
router.include_router(change_labels_router)


class SyncJobCreate(BaseModel):
    type: str = Field(pattern=r'^(initialize|reconcile|full|subtree)$')
    root_department_id: str | None = Field(default=None, max_length=191)
    note: str | None = Field(default=None, max_length=1000)


@router.post('/sync/jobs', status_code=202)
def create_sync_job(body: SyncJobCreate, authorization=Depends(require_admin_write), runtime=Depends(get_runtime)):
    identity, _ = authorization
    from datetime import datetime, timezone
    try:
        job, reused = runtime.jobs.submit(body.type, body.root_department_id, f'admin:{identity.open_id}', datetime.now(timezone.utc).replace(tzinfo=None), body.note)
    except RuntimeError as exc:
        raise HTTPException(409, {'code': str(exc), 'message': '同步任务暂不可创建'})
    return {'data': {'job_id': job.id, 'status': job.status, 'reused': reused}, 'meta': {}}


@router.get('/sync/preflight')
def sync_preflight(identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    """返回同步操作的本地前置条件。"""
    from app.persistence.models import DatasetState, FeishuConnection, SystemSetting
    with runtime.sessions() as db:
        state = db.get(DatasetState, 1)
        connection = db.get(FeishuConnection, 1)
        checks = {
            'database_schema': db.get(SystemSetting, 'task_queue_lock') is not None,
            'feishu_binding': connection is not None and connection.status != 'unconfigured',
            'initialization_complete': state is not None and state.initialization_status == 'complete',
        }
        ready = all(checks.values())
        if not checks['database_schema'] or not checks['feishu_binding']:
            next_action = '检查数据库结构及飞书应用绑定'
        elif not checks['initialization_complete']:
            next_action = '完成初始化向导'
        else:
            next_action = '可执行增量或全量核对'
        checks['coverage_accepted'] = state is not None and state.coverage_status == 'complete'
        return {'data': {'ready': ready, 'checks': checks, 'next_action': next_action}, 'meta': {}}


@router.get('/sync/jobs')
def list_sync_jobs(status: str | None = None, limit: int = Query(50, ge=1, le=200), type: str | None = None, phase: str | None = None, cursor: str | None = None, identity=Depends(get_admin_identity), runtime=Depends(get_runtime), page: int | None = Query(None, ge=1), keyword: str | None = None, sort: str = Query('desc', pattern='^(asc|desc)$'),
                   sort_by: Literal['create_time', 'started_at', 'finished_at'] = 'create_time'):
    with runtime.sessions() as db:
        stmt = select(SyncJob)
        if status == 'completed_with_errors':
            stmt = stmt.where(SyncJob.status == 'succeeded', SyncJob.failure_count > 0)
        elif status == 'succeeded':
            stmt = stmt.where(SyncJob.status == 'succeeded', SyncJob.failure_count == 0)
        elif status:
            stmt = stmt.where(SyncJob.status == status)
        if type: stmt = stmt.where(SyncJob.type == type)
        if phase: stmt = stmt.where(SyncJob.phase == phase)
        if isinstance(keyword, str) and keyword.strip():
            from sqlalchemy import or_
            prefix = keyword.strip()
            stmt = stmt.where(or_(SyncJob.id.startswith(prefix, autoescape=True), SyncJob.name.startswith(prefix, autoescape=True)))
        if isinstance(page, int):
            from sqlalchemy import func
            count = db.scalar(select(func.count()).select_from(stmt.subquery()))
            column = {'create_time': SyncJob.create_time, 'started_at': SyncJob.started_at, 'finished_at': SyncJob.finished_at}[sort_by]
            order = column.asc() if sort == 'asc' else column.desc()
            id_order = SyncJob.id.asc() if sort == 'asc' else SyncJob.id.desc()
            if sort_by != 'create_time':
                stmt = stmt.order_by(column.is_(None))
            rows = list(db.scalars(stmt.order_by(order, id_order).offset((page-1)*limit).limit(limit)))
            from app.admin.sync_views import add_job_context
            return {'data': add_job_context(db, rows, [_job_summary(row) for row in rows]), 'meta': {'total_count': count}}
        stmt = stmt.order_by(SyncJob.create_time.desc(), SyncJob.id.desc()).limit(limit + 1)
        if cursor:
            boundary = db.get(SyncJob, cursor)
            if boundary is None: raise HTTPException(422, {'code': 'INVALID_CURSOR', 'message': '任务分页位置已失效'})
            from sqlalchemy import or_, and_
            stmt = stmt.where(or_(SyncJob.create_time < boundary.create_time, and_(SyncJob.create_time == boundary.create_time, SyncJob.id < boundary.id)))
        rows = list(db.scalars(stmt))
        from app.admin.sync_views import add_job_context
        page = rows[:limit]
        return {'data': add_job_context(db, page, [_job_summary(row) for row in page]), 'meta': {'next_cursor': page[-1].id if len(rows) > limit else None}}


def _job_summary(row):
    return {'job_id': row.id, 'name': row.name, 'type': row.type, 'trigger_source': row.trigger_source, 'description': row.description, 'status': row.status, 'attempt': row.attempt, 'execution_count': row.execution_count, 'retry_count': row.retry_count, 'total_count': row.total_count, 'success_count': row.success_count, 'failure_count': row.failure_count, 'phase': row.phase, 'error_code': row.error_code, 'error_detail': row.error_detail, 'create_time': utc_datetime(row.create_time), 'update_time': utc_datetime(row.update_time), 'started_at': utc_datetime(row.started_at), 'finished_at': utc_datetime(row.finished_at)}


@router.get('/sync/jobs/{job_id}')
def get_sync_job(job_id: str, identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        row = db.get(SyncJob, job_id)
        if row is None: raise HTTPException(404, {'code': 'SYNC_JOB_NOT_FOUND', 'message': '同步任务不存在'})
        from app.admin.sync_views import add_job_context, job_details
        data = add_job_context(db, [row], [_job_summary(row)])[0]
        data['details'] = job_details(db, job_id)
        return {'data': data, 'meta': {}}


@router.get('/sync/jobs/{job_id}/progress')
def sync_job_progress(job_id: str, identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        row = db.get(SyncJob, job_id)
        if row is None: raise HTTPException(404, {'code': 'SYNC_JOB_NOT_FOUND', 'message': '同步任务不存在'})
        from app.admin.sync_views import add_job_context
        data = add_job_context(db, [row], [_job_summary(row)])[0]
        data['result_revision'] = row.result_revision
        return {'data': data, 'meta': {}}


@router.get('/sync/jobs/{job_id}/results', summary='查询同步任务结果')
def list_sync_job_results(
        job_id: str, object_type: Literal['employee', 'department'] = 'employee',
        change_type: Literal['changed', 'unchanged', 'create', 'update', 'delete'] | None = None,
        status: Literal['succeeded', 'failed', 'pending'] | None = None,
        keyword: str | None = Query(None, max_length=255), page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100), identity=Depends(get_admin_identity),
        runtime: Runtime = Depends(get_runtime)):
    from app.admin.sync_views import job_result_page

    with runtime.sessions() as db:
        job = db.get(SyncJob, job_id)
        if job is None:
            raise HTTPException(404, {'code': 'SYNC_JOB_NOT_FOUND', 'message': '同步任务不存在'})
        return job_result_page(db, job, object_type=object_type, change_type=change_type, status=status,
                               keyword=keyword, page=page, page_size=page_size)


@router.get('/sync/jobs/{job_id}/results/raw', summary='查询同步任务结果的原始记录')
def get_sync_job_raw_results(
        job_id: str, object_type: Literal['employee', 'department'],
        object_id: str = Query(..., min_length=1, max_length=191), identity=Depends(get_admin_identity),
        runtime: Runtime = Depends(get_runtime)):
    from app.admin.sync_views import job_result_raw

    with runtime.sessions() as db:
        if db.get(SyncJob, job_id) is None:
            raise HTTPException(404, {'code': 'SYNC_JOB_NOT_FOUND', 'message': '同步任务不存在'})
        return {'data': job_result_raw(db, job_id, object_type, object_id), 'meta': {}}


@router.post('/sync/jobs/{job_id}/retry', status_code=202)
def retry_sync_job(job_id: str, authorization=Depends(require_admin_write), runtime=Depends(get_runtime)):
    identity, _ = authorization
    from datetime import datetime, timezone
    try:
        job = runtime.jobs.retry(job_id, f'admin:{identity.open_id}', datetime.now(timezone.utc).replace(tzinfo=None))
    except ValueError as exc:
        raise HTTPException(409, {'code': 'SYNC_JOB_NOT_RETRYABLE', 'message': str(exc)})
    return {'data': _job_summary(job), 'meta': {}}


@router.get("/status")
def admin_status(identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    import json
    from app.feishu.health import event_connection_summary
    from app.persistence.models import DatasetState, SystemSetting, EventInbox
    from sqlalchemy import func
    settings=get_settings()
    try:
        data, meta = runtime.reads.status()
    except RuntimeError as exc:
        if str(exc) != 'INITIALIZATION_INCOMPLETE': raise
        with runtime.sessions() as db:
            state=db.get(DatasetState,1)
            data={'initialization_status':'pending','coverage_status':'unknown'}
            meta={'dataset_epoch':state.dataset_epoch if state else 'pending','data_version':state.data_version if state else 0}
    with runtime.sessions() as db:
        from app.admin.sync_views import initialization_date, sync_summary
        data['initialized_at'] = initialization_date(db)
        data['sync_summary'] = sync_summary(db)
        processed=db.get(SystemSetting,'last_event_processed_at')
        data['connection']=event_connection_summary(settings, db)
        data['last_event_processed_at']=processed.value if processed else None
        data['failed_event_count']=db.scalar(select(func.count()).select_from(EventInbox).where(EventInbox.status=='failed')) or 0
    data['coverage_acceptance']={'reference':settings.coverage_acceptance_reference,'all_members_verified':settings.coverage_all_members_verified,'departmentless_verified':settings.coverage_departmentless_verified}
    from app.sync.coverage import CoverageService
    persisted=CoverageService(runtime.sessions).get()
    if persisted: data['coverage_acceptance']=persisted
    return {"data": data, "meta": meta}


class EventMonitorConfig(BaseModel):
    normal_minutes: int = Field(strict=True, gt=0)
    disconnect_minutes: int = Field(strict=True, gt=0)

    @field_validator('disconnect_minutes')
    @classmethod
    def validate_disconnect(cls, value, info):
        if value <= info.data.get('normal_minutes', 0):
            raise ValueError('断连异常时间必须大于断连提醒时间')
        return value


@router.get('/settings/event-monitor')
def get_event_monitor(identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    from app.feishu.health import event_monitor_config
    with runtime.sessions() as db:
        return {'data': event_monitor_config(db), 'meta': {}}


@router.put('/settings/event-monitor')
def put_event_monitor(body: EventMonitorConfig, authorization=Depends(require_admin_write), runtime=Depends(get_runtime)):
    from app.feishu.health import save_event_monitor_config
    identity, _ = authorization
    return {'data': save_event_monitor_config(runtime.sessions, body.model_dump(), f'admin:{identity.open_id}'), 'meta': {}}


@router.get('/sync/pending-objects')
def list_pending_objects(identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    from app.admin.sync_views import pending_object_rows
    with runtime.sessions() as db:
        return {'data': pending_object_rows(db), 'meta': {}}


class ReconcileSchedule(BaseModel):
    enabled: bool = Field(strict=True)
    local_time: str = Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    timezone: str = Field(pattern=r'^Asia/Shanghai$')


class CustomAttrs(BaseModel):
    permission_role: str | None = Field(default=None, max_length=191)
    store_attribute: str | None = Field(default=None, max_length=191)
    employee_type_options: dict[str, str] | None = None
    previous_employee_type_options: dict[str, str] | None = None


@router.get('/settings/custom-attrs')
def get_custom_attrs(identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    from app.feishu.binding import custom_attrs
    return {'data': custom_attrs(runtime.sessions), 'meta': {}}


@router.put('/settings/custom-attrs')
def put_custom_attrs(body: CustomAttrs, authorization=Depends(require_admin_write), runtime=Depends(get_runtime)):
    from app.feishu.binding import EmployeeTypeConflict, put_custom_attrs
    try:
        value = put_custom_attrs(runtime.sessions, body.model_dump(exclude_none=True, exclude={'previous_employee_type_options'}),
                                 previous=body.previous_employee_type_options)
    except EmployeeTypeConflict:
        raise HTTPException(409, {'code': 'EMPLOYEE_TYPES_CONFLICT', 'message': '人员类型已被其他管理员修改，请刷新后重新核对'})
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, {'code': str(exc), 'message': '自定义字段映射无效'})
    return {'data': value, 'meta': {}}


@router.get('/settings/reconcile-schedule')
def get_schedule(identity=Depends(get_admin_identity),runtime=Depends(get_runtime)):
    from app.sync.settings import ScheduleService
    return {'data':ScheduleService(runtime.sessions).get(),'meta':{}}


@router.put('/settings/reconcile-schedule')
def put_schedule(body: ReconcileSchedule,authorization=Depends(require_admin_write),runtime=Depends(get_runtime)):
    from app.sync.settings import ScheduleService
    identity,_=authorization
    try:
        value = ScheduleService(runtime.sessions).put(body.model_dump(),f'admin:{identity.open_id}')
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(409 if code == 'INITIALIZATION_INCOMPLETE' else 422, {'code': code, 'message': '定时同步暂不可启用' if code == 'INITIALIZATION_INCOMPLETE' else '定时同步配置无效'})
    return {'data':value,'meta':{}}


@router.get("/departments")
def admin_departments(parent_id: str | None = None, root_id: str | None = None, include_descendants: bool = False, include_inactive: bool = False, limit: int = Query(100, ge=1, le=500), cursor: str | None = None, dataset_epoch: str | None = None, data_version: int | None = None, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.list_departments(parent_id=parent_id, root_id=root_id, include_descendants=include_descendants, include_inactive=include_inactive, limit=limit, cursor=cursor, dataset_epoch=dataset_epoch, data_version=data_version)
    return {"data": data, "meta": meta}


@router.get("/departments/{department_id}")
def admin_department(department_id: str, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.get_department(department_id)
    if data is None:
        raise HTTPException(404, {"code": "DEPARTMENT_NOT_FOUND", "message": "部门不存在"})
    return {"data": data, "meta": meta}


@router.get('/departments/{department_id}/details')
def admin_department_details(department_id: str, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    from app.directory.details import department_details
    data, meta = department_details(runtime, department_id)
    if data is None:
        raise HTTPException(404, {'code': 'DEPARTMENT_NOT_FOUND', 'message': '部门不存在'})
    return {'data': data, 'meta': meta}


@router.get('/departments/{department_id}/chat')
def admin_department_chat(department_id: str, chat_id: str = Query(min_length=1, max_length=191),
                          identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime), settings=Depends(get_settings)):
    import httpx
    from app.directory.details import live_chat
    from app.feishu.client import FeishuClient
    from app.persistence.models import Department
    with runtime.sessions.begin() as db:
        state = runtime.reads._state(db)
        row = db.get(Department, department_id)
        if row is None:
            raise HTTPException(404, {'code': 'DEPARTMENT_NOT_FOUND', 'message': '部门不存在'})
        if row.chat_id != chat_id:
            raise HTTPException(409, {'code': 'CHAT_BINDING_CHANGED', 'message': '部门群绑定已变化，请重新读取部门资料'})
        meta = runtime.reads._meta(state)
    if not settings.feishu_app_id or not settings.feishu_app_secret:
        raise HTTPException(503, {'code': 'FEISHU_NOT_CONFIGURED', 'message': '飞书应用尚未配置'})
    try:
        with httpx.Client(timeout=5, follow_redirects=False) as http:
            api = FeishuClient.from_settings(settings, runtime.sessions, http=http)
            return {'data': live_chat(runtime.sessions, api, chat_id), 'meta': meta}
    except RuntimeError as exc:
        message = ('读取部门群资料需要飞书群信息只读权限（im:chat:read）'
                   if str(exc) == 'FEISHU_PERMISSION_REQUIRED' else '部门群资料暂无法读取，请稍后重试')
        raise HTTPException(502, {'code': 'FEISHU_CHAT_UNAVAILABLE', 'message': message}) from None


@router.get("/employees")
def admin_employees(department_id: str | None = None, include_descendants: bool = False, store_id: str | None = None, primary_store_id: str | None = None, include_inactive: bool = False, limit: int = Query(100, ge=1, le=500), cursor: str | None = None, dataset_epoch: str | None = None, data_version: int | None = None, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.list_employees(department_id=department_id, include_descendants=include_descendants, store_id=store_id, primary_store_id=primary_store_id, include_inactive=include_inactive, limit=limit, cursor=cursor, dataset_epoch=dataset_epoch, data_version=data_version)
    return {"data": data, "meta": meta}


@router.get("/employees/{employee_id}")
def admin_employee(employee_id: str, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    from app.directory.organization import OrganizationService
    data, meta = OrganizationService(runtime.sessions, runtime.reads).employee(employee_id)
    if data is None:
        raise HTTPException(404, {"code": "EMPLOYEE_NOT_FOUND", "message": "员工不存在"})
    return {"data": data, "meta": meta}


@router.get("/stores")
def admin_stores(include_inactive: bool = False, limit: int = Query(100, ge=1, le=500), cursor: str | None = None, dataset_epoch: str | None = None, data_version: int | None = None, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.list_stores(include_inactive=include_inactive, limit=limit, cursor=cursor, dataset_epoch=dataset_epoch, data_version=data_version)
    return {"data": data, "meta": meta}


@router.get("/stores/{store_id}")
def admin_store(store_id: str, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.get_store(store_id)
    if data is None:
        raise HTTPException(404, {"code": "STORE_NOT_FOUND", "message": "门店不存在"})
    return {"data": data, "meta": meta}


@router.get("/stores/{store_id}/employees")
def admin_store_employees(store_id: str, membership: str = Query("all", pattern="^(all|primary)$"), include_inactive: bool = False, limit: int = Query(100, ge=1, le=500), cursor: str | None = None, dataset_epoch: str | None = None, data_version: int | None = None, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    data, meta = runtime.reads.list_store_employees(store_id, membership=membership, include_inactive=include_inactive, limit=limit, cursor=cursor, dataset_epoch=dataset_epoch, data_version=data_version)
    return {"data": data, "meta": meta}


class StoreChange(BaseModel):
    department_id: str = Field(min_length=1, max_length=191)
    is_store: bool
    store_code: str | None = Field(default=None, max_length=128)
    notes: str | None = None


class StoreBatch(BaseModel):
    data_version: int
    changes: list[StoreChange] = Field(min_length=1, max_length=500)


def _patches(body: StoreBatch) -> list[StorePatch]:
    return [StorePatch(
        department_id=change.department_id,
        is_store=change.is_store,
        store_code=change.store_code if "store_code" in change.model_fields_set else UNSET,
        notes=change.notes if "notes" in change.model_fields_set else UNSET,
    ) for change in body.changes]


def _store_error(exc: InvalidStoreChanges):
    raise HTTPException(422, {"code": "INVALID_STORE_CHANGES", "message": "门店修改无效", "fields": [error.__dict__ for error in exc.errors]})


@router.post("/stores/batch/preview")
def preview_stores(body: StoreBatch, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    try:
        data = StoreAdminService(runtime.sessions).preview(_patches(body), body.data_version)
    except InvalidStoreChanges as exc:
        _store_error(exc)
    return {"data": data, "meta": {"data_version": data["data_version"]}}


@router.post("/stores/batch/apply")
def apply_stores(body: StoreBatch, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    identity, _ = authorization
    try:
        data = StoreAdminService(runtime.sessions).apply(_patches(body), body.data_version, f"admin:{identity.open_id}", datetime.now(timezone.utc).replace(tzinfo=None))
    except InvalidStoreChanges as exc:
        _store_error(exc)
    return {"data": data, "meta": {"data_version": data["data_version"]}}


@router.patch("/stores/{store_id}")
def patch_store(store_id: str, body: StoreChange, data_version: int, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    if body.department_id != store_id:
        raise HTTPException(422, {"code": "STORE_ID_MISMATCH", "message": "路径与请求中的部门 ID 不一致"})
    return apply_stores(StoreBatch(data_version=data_version, changes=[body]), authorization, runtime)


@router.get('/organization-changes')
def list_organization_changes(
        object_type: str = Query('employee', pattern='^(employee|department)$'),
        object_id: str | None = Query(None, max_length=191),
        event_id: str | None = Query(None, max_length=191),
        record_id: int | None = Query(None, ge=1, le=9223372036854775807),
        keyword: str | None = Query(None, max_length=255),
        source: str | None = Query(None, pattern='^(initialize|full|subtree|reconcile|event)$'),
        action: str | None = Query(None, pattern='^(create|update|deactivate|reactivate)$'),
        actor: str | None = Query(None, max_length=255),
        committed_after: datetime | None = None, committed_before: datetime | None = None,
        view: str = Query('all', pattern='^(all|grouped)$'),
        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
        identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    from app.sync.change_records import organization_changes
    for boundary in (committed_after, committed_before):
        if boundary is not None and boundary.tzinfo is None:
            raise HTTPException(422, {'code': 'VALIDATION_ERROR', 'message': '日志时间必须包含 UTC 时区'})
    if committed_after and committed_before and committed_after > committed_before:
        raise HTTPException(422, {'code': 'VALIDATION_ERROR', 'message': '开始时间不能晚于结束时间'})
    with runtime.sessions() as db:
        return organization_changes(
            db, object_type=object_type, object_id=object_id, event_id=event_id, record_id=record_id, keyword=keyword, source=source,
            action=action, actor=actor, view=view, page=page, page_size=page_size,
            committed_after=committed_after.astimezone(timezone.utc).replace(tzinfo=None) if committed_after else None,
            committed_before=committed_before.astimezone(timezone.utc).replace(tzinfo=None) if committed_before else None,
        )

@router.get("/change-logs")
def change_logs(object_type: str | None = None, object_id: str | None = None, source: str | None = None, job_id: str | None = None, actor: str | None = None, action: str | None = None, committed_after: datetime | None = None, committed_before: datetime | None = None, limit: int = Query(100, ge=1, le=500), cursor: int | None = None, identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    if action not in (None,'create','update','delete'):
        raise HTTPException(422,{'code':'VALIDATION_ERROR','message':'action 必须为 create/update/delete'})
    for boundary in (committed_after,committed_before):
        if boundary is not None and boundary.tzinfo is None:
            raise HTTPException(422,{'code':'VALIDATION_ERROR','message':'日志时间必须包含 UTC 时区'})
    with runtime.sessions() as db:
        stmt = select(ChangeLog).order_by(ChangeLog.id.desc()).limit(limit + 1)
        for column, value in ((ChangeLog.object_type, object_type), (ChangeLog.object_id, object_id), (ChangeLog.source, source), (ChangeLog.job_id, job_id), (ChangeLog.actor,actor)):
            if value is not None:
                stmt = stmt.where(column == value)
        from sqlalchemy import JSON, or_, not_
        before_null=or_(ChangeLog.before_data.is_(None),ChangeLog.before_data==JSON.NULL)
        after_null=or_(ChangeLog.after_data.is_(None),ChangeLog.after_data==JSON.NULL)
        if action=='create': stmt=stmt.where(before_null)
        if action=='delete': stmt=stmt.where(after_null,not_(before_null))
        if action=='update': stmt=stmt.where(not_(before_null),not_(after_null))
        if committed_after: stmt=stmt.where(ChangeLog.committed_at>=committed_after.astimezone(timezone.utc).replace(tzinfo=None))
        if committed_before: stmt=stmt.where(ChangeLog.committed_at<=committed_before.astimezone(timezone.utc).replace(tzinfo=None))
        if cursor is not None:
            stmt = stmt.where(ChangeLog.id < cursor)
        rows = list(db.scalars(stmt))
        page = rows[:limit]
        data = [{"id": row.id, "object_type": row.object_type, "object_id": row.object_id, "source": row.source, "actor": row.actor, "job_id": row.job_id, "before": row.before_data, "after": row.after_data, "committed_at": utc_datetime(row.committed_at)} for row in page]
        data = protect_employee_history(db, data)
        for item in data: item['action']='create' if item['before'] is None else 'delete' if item['after'] is None else 'update'
        return {"data": data, "meta": {"next_cursor": str(page[-1].id) if len(rows) > limit else None}}


def _event_summary(row):
    return {
        'event_id': row.event_id, 'event_type': row.event_type, 'object_id': row.object_id,
        'status': row.status, 'attempts': row.attempts, 'received_at': utc_datetime(row.received_at),
        'error_code': row.payload.get('error_code'),
    }


@router.get('/sync/events')
def list_events(
        status: str | None = None, limit: int = Query(100, ge=1, le=500),
        cursor: str | None = None, identity=Depends(get_admin_identity), runtime=Depends(get_runtime),
        page: int | None = Query(None, ge=1), event_type: str | None = Query(None, max_length=128),
        keyword: str | None = Query(None, max_length=191),
        received_after: datetime | None = None, received_before: datetime | None = None,
        sort: str = Query('desc', pattern='^(asc|desc)$'),
        object_type: str | None = Query(None, pattern='^(employee|department)$'),
        object_id: str | None = Query(None, max_length=191)):
    from sqlalchemy import and_, func, or_
    from app.persistence.models import Department, Employee, EventInbox
    for boundary in (received_after, received_before):
        if boundary is not None and boundary.tzinfo is None:
            raise HTTPException(422, {'code': 'VALIDATION_ERROR', 'message': '接收时间必须包含时区'})
    if received_after and received_before and received_after > received_before:
        raise HTTPException(422, {'code': 'VALIDATION_ERROR', 'message': '开始时间不能晚于结束时间'})
    with runtime.sessions() as db:
        stmt = select(EventInbox)
        if isinstance(object_type, str):
            kind = 'user' if object_type == 'employee' else 'department'
            stmt = stmt.where(EventInbox.event_type.startswith(f'contact.{kind}.'))
        if isinstance(object_id, str):
            stmt = stmt.where(EventInbox.object_id == object_id)
        if status:
            stmt = stmt.where(EventInbox.status == status)
        if isinstance(event_type, str) and event_type:
            stmt = stmt.where(EventInbox.event_type == event_type)
        if received_after:
            stmt = stmt.where(EventInbox.received_at >= received_after.astimezone(timezone.utc).replace(tzinfo=None))
        if received_before:
            stmt = stmt.where(EventInbox.received_at <= received_before.astimezone(timezone.utc).replace(tzinfo=None))
        object_name = func.coalesce(Employee.name, Department.name)
        summaries = stmt.add_columns(
            object_name, Employee.avatar_url,
        ).outerjoin(Employee, and_(
            EventInbox.event_type.startswith('contact.user.'),
            Employee.feishu_user_id == EventInbox.object_id,
        )).outerjoin(Department, and_(
            EventInbox.event_type.startswith('contact.department.'),
            Department.feishu_department_id == EventInbox.object_id,
        ))
        term = keyword.strip() if isinstance(keyword, str) else ''
        if term:
            summaries = summaries.where(or_(
                EventInbox.event_id.startswith(term, autoescape=True),
                EventInbox.object_id.startswith(term, autoescape=True),
                object_name.contains(term, autoescape=True),
            ))
        if isinstance(page, int):
            if cursor:
                raise HTTPException(422, {'code': 'VALIDATION_ERROR', 'message': '不能同时使用页码和游标'})
            # 无关键词时，统计总数无需关联目录。
            matches = (summaries if term else stmt).with_only_columns(EventInbox.event_id)
            total = db.scalar(select(func.count()).select_from(matches.subquery()))
            order = (EventInbox.received_at.asc(), EventInbox.event_id.asc()) if sort == 'asc' else (EventInbox.received_at.desc(), EventInbox.event_id.desc())
            rows = db.execute(summaries.order_by(*order).offset((page - 1) * limit).limit(limit)).all() if total else []
            meta = {'total_count': total}
        else:
            if cursor:
                summaries = summaries.where(EventInbox.event_id > cursor)
            rows = db.execute(summaries.order_by(EventInbox.event_id).limit(limit + 1)).all()
            meta = {'next_cursor': rows[limit - 1][0].event_id if len(rows) > limit else None}
        return {'data': [{**_event_summary(event), 'object_name': name, 'object_avatar_url': avatar}
                         for event, name, avatar in rows[:limit]], 'meta': meta}


@router.get('/sync/events/{event_id}')
def get_event(event_id: str, identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    from app.persistence.models import EventInbox
    with runtime.sessions() as db:
        row = db.get(EventInbox, event_id)
        if row is None:
            raise HTTPException(404, {'code': 'EVENT_NOT_FOUND', 'message': '飞书事件不存在'})
        from app.feishu.event_history import event_detail
        from app.admin.event_directory import event_directory, event_custom_labels
        detail = event_detail(row.payload)
        if '.user.' in row.event_type:
            body = row.payload.get('event') or row.payload
            hidden = any(isinstance(body.get(side), dict) and body[side].get('mobile_visible') is False
                         for side in ('object', 'old_object'))
            if hidden or employees_without_visible_mobile(db, [row.object_id]):
                detail = hide_mobile(detail)
        object_type = {'user': 'employee', 'department': 'department'}.get(row.event_type.split('.')[1]) if row.event_type.startswith('contact.') else None
        labels = field_labels(db, object_type) if object_type else {}
        if object_type == 'employee':
            labels.setdefault('enterprise_email', '企业邮箱')
            labels.setdefault('assign_info', '席位')
            labels = event_custom_labels(db, detail['payload'].get('event') or {}, labels)
        return {'data': {**_event_summary(row), **detail, **event_directory(db, row), 'field_labels': labels}, 'meta': {}}


@router.post('/sync/events/{event_id}/retry',status_code=202)
def retry_event(event_id: str,authorization=Depends(require_admin_write),runtime=Depends(get_runtime)):
    from app.persistence.models import EventInbox
    with runtime.sessions.begin() as db:
        row=db.scalar(select(EventInbox).where(EventInbox.event_id==event_id).with_for_update())
        if not row or row.status!='failed' or not row.object_id:
            raise HTTPException(409,{'code':'EVENT_NOT_RETRYABLE','message':'事件未失败或缺少对象标识，请全量核对并核查应用权限'})
        row.status='queued'
        row.payload={k:v for k,v in row.payload.items() if k!='error_code'}
        db.add(ChangeLog(object_type='event',object_id=event_id,source='admin',actor=f'admin:{authorization[0].open_id}',before_data={'status':'failed'},after_data={'status':'queued'},committed_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    return {'data':{'event_id':event_id,'status':'queued'},'meta':{}}


class AllowlistEntry(BaseModel):
    open_id: str = Field(min_length=1, max_length=191)

    @field_validator("open_id")
    @classmethod
    def normalized_open_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("open_id 不能为空")
        return value


@router.get("/admin-allowlist")
def list_allowlist(identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    with runtime.sessions() as db:
        rows = list(db.scalars(select(AdminAllowlist).order_by(AdminAllowlist.open_id)))
        return {"data": [{"open_id": row.open_id, "created_at": utc_datetime(row.created_at)} for row in rows], "meta": {}}


@router.post("/admin-allowlist", status_code=201)
def add_allowlist(body: AllowlistEntry, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    identity, _ = authorization
    runtime.identities.add_admin(body.open_id, f"admin:{identity.open_id}", now)
    return {"data": {"open_id": body.open_id, "created_at": utc_datetime(now)}, "meta": {}}


@router.delete("/admin-allowlist/{open_id}")
def delete_allowlist(open_id: str, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    identity, _ = authorization
    if not runtime.identities.remove_admin(open_id, f"admin:{identity.open_id}", now):
        raise HTTPException(404, {"code": "ADMIN_NOT_FOUND", "message": "管理员不在白名单中"})
    return {"data": {"open_id": open_id, "deleted": True}, "meta": {}}


class ClientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def normalized_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name 不能为空")
        return value


@router.get("/api-clients")
def list_clients(identity=Depends(get_admin_identity), runtime: Runtime = Depends(get_runtime)):
    with runtime.sessions() as db:
        rows = list(db.scalars(select(ApiClient).order_by(ApiClient.created_at, ApiClient.id)))
        return {"data": [{"client_id": row.id, "name": row.name, "created_at": utc_datetime(row.created_at), "revoked_at": utc_datetime(row.revoked_at)} for row in rows], "meta": {}}


@router.post("/api-clients", status_code=201)
def create_client(body: ClientCreate, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    identity, _ = authorization
    record, secret = runtime.identities.create_api_key(body.name, f"admin:{identity.open_id}", datetime.now(timezone.utc).replace(tzinfo=None))
    return {"data": {"client_id": record.id, "name": record.name, "secret": secret, "created_at": utc_datetime(record.created_at)}, "meta": {"secret_shown_once": True}}


@router.post("/api-clients/{client_id}/rotate")
def rotate_client(client_id: str, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    identity, _ = authorization
    result = runtime.identities.rotate_api_key(client_id, f"admin:{identity.open_id}", now)
    if result is None:
        raise HTTPException(404, {"code": "API_CLIENT_NOT_FOUND", "message": "API 客户端不存在或已撤销"})
    record, secret = result
    return {"data": {"client_id": record.id, "name": record.name, "secret": secret, "created_at": utc_datetime(record.created_at)}, "meta": {"secret_shown_once": True, "replaces_client_id": client_id}}


@router.post("/api-clients/{client_id}/revoke")
def revoke_client(client_id: str, authorization=Depends(require_admin_write), runtime: Runtime = Depends(get_runtime)):
    identity, _ = authorization
    if not runtime.identities.revoke_api_key_audited(client_id, f"admin:{identity.open_id}", datetime.now(timezone.utc).replace(tzinfo=None)):
        raise HTTPException(404, {"code": "API_CLIENT_NOT_FOUND", "message": "API 客户端不存在"})
    return {"data": {"client_id": client_id, "revoked": True}, "meta": {}}
