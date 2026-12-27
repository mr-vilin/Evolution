"""同步中心只读视图：采集进度与已提交对象变更分别呈现。"""
import json
from collections import defaultdict
from datetime import datetime

from sqlalchemy import func, literal, select, union, union_all

from app.persistence.models import ChangeLog, Department, Employee, LoginIdentity, PendingFact, SyncJob, SyncJobDetail, SystemSetting
from app.sync.change_records import historical_object_name, visible_record_ids
from app.sync.collector import object_error_message
from app.directory.mobile_visibility import protect_employee_history
from app.web import utc_datetime


def pending_object_keys():
    return union(
        select(PendingFact.object_type, PendingFact.source_id),
        select(literal('department'), Department.id).where(Department.sync_quality == 'pending_verification'),
        select(literal('employee'), Employee.id).where(Employee.sync_quality == 'pending_verification'),
    )


def pending_object_rows(db):
    rows = []
    for kind, identifier in db.execute(pending_object_keys()):
        model = Department if kind == 'department' else Employee
        record = db.get(model, identifier)
        pending = db.get(PendingFact, (kind, identifier))
        data = pending.normalized_data if pending else {}
        rows.append({
            'object_type': kind, 'object_id': identifier,
            'object_name': getattr(record, 'name', None) or data.get('name'),
            'avatar_url': getattr(record, 'avatar_url', None),
            'reason_code': pending.error_code if pending else 'PENDING_VERIFICATION',
            'last_sync_at': utc_datetime(getattr(record, 'last_sync_at', None)),
            'updated_at': utc_datetime(pending.updated_at) if pending else None,
        })
    return sorted(rows, key=lambda row: (row['object_type'], row['object_name'] or '', row['object_id']))


def sync_summary(db):
    latest_job = db.execute(
        select(SyncJob.id, SyncJob.status, SyncJob.failure_count).order_by(SyncJob.create_time.desc(), SyncJob.id.desc()).limit(1)
    ).one_or_none()
    pending_objects = pending_object_keys().subquery()
    return {
        'latest_job': {'job_id': latest_job.id, 'status': 'completed_with_errors' if latest_job.status == 'succeeded' and latest_job.failure_count else latest_job.status} if latest_job else None,
        'pending_object_count': db.scalar(select(func.count()).select_from(pending_objects)),
    }


def progress_records(db, jobs):
    keys = ['job_progress:' + job.id for job in jobs]
    if not keys:
        return {}
    return {row.setting_key.removeprefix('job_progress:'): json.loads(row.value)
            for row in db.scalars(select(SystemSetting).where(SystemSetting.setting_key.in_(keys)))}


def job_progress(row, observation=None):
    # 重试前的计数不能冒充本次采集；仅使用本次开始之后保存的快照。
    progress = observation or {}
    observed = progress.get('observed_at')
    if not row.started_at or not observed or datetime.fromisoformat(observed).replace(tzinfo=None) < row.started_at.replace(tzinfo=None):
        progress = {}
    if row.status == 'succeeded':
        processed = (row.success_count or 0) + (row.failure_count or 0)
        total = row.total_count
        # 旧发布器对同时处于已采集集合及待核实集合的对象重复加总。
        collected = (progress.get('departments_total'), progress.get('employees_total'))
        if (total is not None and total > processed and not row.failure_count
                and progress.get('phase') == 'publishing'
                and all(isinstance(value, int) for value in collected) and sum(collected) == processed):
            total = processed
        kind = 'published'
    else:
        processed = progress.get('departments_processed', 0) + progress.get('employees_processed', 0)
        totals = (progress.get('departments_total'), progress.get('employees_total'))
        total = sum(totals) if all(value is not None for value in totals) else None
        kind = 'collection'
    return {'processed_count': processed, 'progress_total': total, 'progress_known': total is not None,
            'progress_kind': kind, 'collection_progress': progress or None}


def add_job_context(db, rows, summaries):
    records = progress_records(db, rows)
    roots = {row.root_department_id for row in rows if row.root_department_id}
    names = dict(db.execute(select(Department.id, Department.name).where(Department.id.in_(roots))).all()) if roots else {}
    actors = {row.requested_by.removeprefix('admin:') for row in rows}
    identities = dict(db.execute(select(LoginIdentity.open_id, LoginIdentity.user_id).where(LoginIdentity.open_id.in_(actors))).all()) if actors else {}
    user_ids = actors | set(identities.values())
    people = list(db.scalars(select(Employee).where((Employee.id.in_(user_ids)) | (Employee.open_id.in_(actors))))) if actors else []
    person_names = {identifier: person.name for person in people for identifier in (person.id, person.feishu_user_id, person.open_id) if identifier}
    for row, summary in zip(rows, summaries):
        summary.update(job_progress(row, records.get(row.id)))
        if row.status == 'succeeded' and summary['progress_total'] != row.total_count:
            detail_count = db.scalar(select(func.count()).select_from(SyncJobDetail).where(
                SyncJobDetail.job_id == row.id, SyncJobDetail.attempt == row.attempt, SyncJobDetail.status == 'succeeded'))
            if detail_count == summary['processed_count']:
                summary['total_count'] = summary['progress_total']
            else:
                summary['progress_total'] = row.total_count
        if row.status == 'succeeded':
            # 兼容旧版自动重试成功后残留的任务错误，异常对象仍按明细计数展示。
            summary['error_code'] = summary['error_detail'] = None
            summary['display_status'] = 'completed_with_errors' if row.failure_count else 'succeeded'
        summary['root_department_id'] = row.root_department_id
        summary['root_department_name'] = names.get(row.root_department_id)
        source = row.trigger_source or row.requested_by
        automatic = row.requested_by in ('schedule', 'listener:startup', 'listener:reconnected', 'system', 'startup')
        summary['trigger_label'] = {'schedule': '每日定时', 'listener:startup': '系统启动',
            'listener:reconnected': '连接恢复', 'system': '系统触发', 'startup': '系统启动',
            'agent': '智能体调用', 'mcp': '智能体调用', 'human_agent': '智能体调用', 'ci_agent': '流水线调用',
            'coverage': '覆盖范围重新确认', 'api': 'API 调用', 'manual': '手动', 'admin': '手动'}.get(source, '手动' if row.requested_by.startswith('admin:') or row.type == 'initialize' else '其他触发')
        if row.retry_count and row.requested_by.startswith('admin:'):
            summary['trigger_label'] = '手动重试'
        actor = row.requested_by.removeprefix('admin:')
        summary['executor_name'] = '系统' if automatic else person_names.get(identities.get(actor, actor), person_names.get(actor, actor))
        person = next((person for person in people if actor in (person.id, person.open_id, person.feishu_user_id) or identities.get(actor) == person.id), None)
        summary['executor_avatar_url'] = person.avatar_url if person else None
    return summaries


def _detail_query(job):
    return select(SyncJobDetail).where(SyncJobDetail.job_id == job.id, SyncJobDetail.attempt == job.attempt)


def _log_query(job_id, object_type=None):
    kinds = ('employee', 'membership') if object_type == 'employee' else (
        ('department',) if object_type == 'department' else ('employee', 'department', 'membership'))
    return select(ChangeLog).where(ChangeLog.job_id == job_id, ChangeLog.object_type.in_(kinds))


def _raw_record(log):
    return {'id': log.id, 'object_type': log.object_type,
            'action': 'create' if log.before_data is None else 'delete' if log.after_data is None else 'update',
            'before': log.before_data, 'after': log.after_data, 'committed_at': utc_datetime(log.committed_at)}


def _record_fields(kind, status, logs, include_raw):
    record_ids = visible_record_ids(logs)
    change_type = None
    if record_ids:
        own = [log for log in logs if log.object_type == kind and log.source == 'feishu']
        change_type = ('create' if any(log.before_data is None for log in own) else
                       'delete' if any(log.after_data is None for log in own) else 'update')
    elif status == 'succeeded':
        change_type = 'unchanged'
    fields = {'record_ids': record_ids, 'change_type': change_type}
    if include_raw:
        fields['changes'] = [_raw_record(log) for log in logs]
    else:
        fields['has_raw_changes'] = bool(logs)
    return fields


def _job_result_rows(db, job, object_type=None, *, include_raw=False):
    detail_query = _detail_query(job)
    if object_type:
        detail_query = detail_query.where(SyncJobDetail.object_type == object_type)
    logs_by_object = defaultdict(list)
    for log in db.scalars(_log_query(job.id, object_type).order_by(ChangeLog.committed_at, ChangeLog.id)):
        kind = 'employee' if log.object_type == 'membership' else log.object_type
        logs_by_object[(kind, log.object_id)].append(log)

    for detail in db.scalars(detail_query.order_by(SyncJobDetail.id)):
        logs = logs_by_object.pop((detail.object_type, detail.object_id), [])
        own = [log for log in logs if log.object_type == detail.object_type]
        action = ('failed' if detail.status == 'failed' else
                  'create' if any(log.before_data is None for log in own) else
                  'delete' if any(log.before_data is not None and log.after_data is None for log in own) else
                  'update' if logs else 'unchanged' if detail.status == 'succeeded' else 'pending')
        yield {'id': detail.id, 'object_type': detail.object_type, 'object_id': detail.object_id,
               'object_name': (detail.object_name or '').strip() or historical_object_name(logs),
               'status': detail.status, 'action': action,
               'error_code': detail.error_code,
               'error_message': (object_error_message(detail.object_type, detail.error_code, detail.error_message)
                                 if detail.status == 'failed' and detail.object_type == 'employee' else detail.error_message),
               'attempt': detail.attempt, 'started_at': utc_datetime(detail.started_at),
               'finished_at': utc_datetime(detail.finished_at), 'change_log_id': detail.change_log_id,
               **_record_fields(detail.object_type, detail.status, logs, include_raw)}

    # 覆盖降级、关系失效等也可能仅产生日志。
    for (kind, identifier), logs in logs_by_object.items():
        yield {'id': f'log-{logs[0].id}', 'object_type': kind, 'object_id': identifier,
               'object_name': historical_object_name(logs), 'status': 'succeeded', 'action': 'update',
               **_record_fields(kind, 'succeeded', logs, include_raw)}


def _fill_missing_employee_names(db, rows):
    # 仅旧任务缺少快照时批量查档案，包括已离职成员。搜索与显示共用补齐后的姓名。
    missing = [row for row in rows if row['object_type'] == 'employee' and not row['object_name']]
    if not missing:
        return
    ids = {row['object_id'] for row in missing}
    names = dict(db.execute(select(Employee.id, Employee.name).where(Employee.id.in_(ids))).all())
    for row in missing:
        row['object_name'] = (names.get(row['object_id']) or '').strip() or row['object_id']


def _add_result_avatars(db, rows):
    employee_ids = {row['object_id'] for row in rows if row['object_type'] == 'employee'}
    if employee_ids:
        avatars = dict(db.execute(select(Employee.id, Employee.avatar_url).where(Employee.id.in_(employee_ids))).all())
        for row in rows:
            if row['object_type'] == 'employee':
                row['avatar_url'] = avatars.get(row['object_id'])


def job_details(db, job_id):
    rows = list(_job_result_rows(db, db.get(SyncJob, job_id), include_raw=True))
    _fill_missing_employee_names(db, rows)
    _add_result_avatars(db, rows)
    return protect_employee_history(db, rows)


def _result_object_counts(db, job):
    objects = union_all(
        _detail_query(job).with_only_columns(SyncJobDetail.object_type, SyncJobDetail.object_id),
        _log_query(job.id).with_only_columns(ChangeLog.object_type, ChangeLog.object_id),
    )
    ids_by_kind = defaultdict(set)
    for kind, identifier in db.execute(objects):
        ids_by_kind['employee' if kind == 'membership' else kind].add(identifier)
    return {kind: len(ids_by_kind[kind]) for kind in ('employee', 'department')}


def job_result_page(db, job, *, object_type, change_type, keyword, page, page_size, status=None):
    change_types = {'create', 'update', 'delete'} if change_type == 'changed' else {change_type}
    search = (keyword or '').strip().lower()
    matched = []
    for row in _job_result_rows(db, job, object_type):
        result_status = row['status'] if row['status'] in ('succeeded', 'failed') else 'pending'
        if status and result_status != status:
            continue
        if change_type and row['change_type'] not in change_types:
            continue
        matched.append(row)
    _fill_missing_employee_names(db, matched)
    if search:
        matched = [row for row in matched if search in (row['object_name'] or '').lower()
                   or search in row['object_id'].lower()]
    total = len(matched)
    requested_page = page
    page = min(page, max(1, (total + page_size - 1) // page_size))
    start = (page - 1) * page_size
    rows = matched[start:start + page_size]
    _add_result_avatars(db, rows)
    return {'data': rows, 'meta': {'total': total, 'page': page, 'requested_page': requested_page, 'page_size': page_size,
                                  'object_counts': _result_object_counts(db, job),
                                  'result_revision': job.result_revision, 'attempt': job.attempt, 'status': job.status}}


def job_result_raw(db, job_id, object_type, object_id):
    stmt = _log_query(job_id, object_type).where(ChangeLog.object_id == object_id)
    # 数据库排序规则允许忽略大小写与重音，历史记录归并和脱敏使用精确对象 ID。
    changes = [_raw_record(log) for log in db.scalars(stmt.order_by(ChangeLog.committed_at, ChangeLog.id))
               if log.object_id == object_id]
    if changes and object_type == 'employee':
        [row] = protect_employee_history(db, [{'object_type': object_type, 'object_id': object_id, 'changes': changes}])
        return row['changes']
    return changes


def initialization_date(db):
    from app.initialization.service import load_flow
    completed = load_flow(db).get('completed_at')
    if completed:
        return utc_datetime(datetime.fromisoformat(completed))
    finished = db.scalar(select(SyncJob.finished_at).where(SyncJob.type == 'initialize',
                         SyncJob.status == 'succeeded').order_by(SyncJob.finished_at).limit(1))
    return utc_datetime(finished)
