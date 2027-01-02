"""从已提交的组织同步审计事实生成面向管理员的对象变更记录。"""
from collections import defaultdict

from sqlalchemy import or_, select

from app.persistence.models import ChangeLog, Department, Employee, EmployeeDepartment, EventInbox, LoginIdentity, SyncJob
from app.directory.mobile_visibility import protect_employee_history
from app.admin.change_labels import field_labels
from app.web import utc_datetime


SYNC_SOURCES = {'initialize', 'full', 'subtree', 'reconcile', 'event'}
TECHNICAL_FIELDS = {'id', 'sync_quality', 'field_readability', 'sort_order', 'last_sync_at'}
AUTOMATIC_ACTORS = {'schedule', 'listener:startup', 'listener:reconnected', 'system', 'startup', 'sync'}


def _executor(db, requested_by):
    if not requested_by or requested_by in AUTOMATIC_ACTORS or requested_by.startswith('system:'):
        return {'name': '系统', 'avatar_url': None, 'is_user': False}
    actor = requested_by.removeprefix('admin:')
    identity = db.get(LoginIdentity, actor)
    user_id = identity.user_id if identity else actor
    person = db.scalar(select(Employee).where(
        (Employee.id == user_id) | (Employee.feishu_user_id == user_id) | (Employee.open_id == actor)
    ).limit(1))
    return {'name': person.name if person else actor, 'avatar_url': person.avatar_url if person else None,
            'is_user': person is not None or requested_by.startswith('admin:')}


def executor_name(db, requested_by):
    return _executor(db, requested_by)['name']


def _merge_value(fields, key, before, after):
    if key in fields:
        fields[key] = (fields[key][0], after)
    else:
        fields[key] = (before, after)


def _relation_values(data):
    if 'relations' in data:
        return {str(item[0]): ('主部门' if item[1] else '所属部门') if item[2] else '归属已失效'
                for item in data['relations']}
    if 'department_id' in data:
        return {str(data['department_id']): ('主部门' if data.get('primary') else '所属部门') if data.get('active') else '归属已失效'}
    return {}


def _membership_snapshots(db, employee_ids, *, since=None):
    # Reverse the logged relation changes, using full snapshots whenever available.
    if not employee_ids:
        return {}
    current = defaultdict(dict)
    for relation in db.scalars(select(EmployeeDepartment).where(EmployeeDepartment.employee_id.in_(employee_ids))):
        current[relation.employee_id][relation.department_id] = (
            '主部门' if relation.is_primary else '所属部门') if relation.is_active else '归属已失效'
    snapshots = {}
    stmt = select(ChangeLog).where(ChangeLog.object_type == 'membership', ChangeLog.source == 'feishu',
                                   ChangeLog.object_id.in_(employee_ids))
    if since is not None:
        stmt = stmt.where(ChangeLog.committed_at >= since)
    for log in db.scalars(stmt.order_by(ChangeLog.committed_at.desc(), ChangeLog.id.desc())):
        before, after = log.before_data or {}, log.after_data or {}
        old, new = _relation_values(before), _relation_values(after)
        latest = new if 'relations' in after else {**current[log.object_id], **new}
        previous = old if 'relations' in before else {**latest, **old}
        if 'relations' not in before:
            for identifier in new.keys() - old.keys():
                previous.pop(identifier, None)
        snapshots[log.id] = (previous, latest)
        current[log.object_id] = previous
    return snapshots


def _record_membership_snapshots(db, logs):
    membership = [log for log in logs if log.object_type == 'membership']
    if not membership:
        return {}
    if all('relations' in (log.before_data or {}) and 'relations' in (log.after_data or {}) for log in membership):
        return {log.id: (_relation_values(log.before_data), _relation_values(log.after_data)) for log in membership}
    return _membership_snapshots(db, {log.object_id for log in membership},
                                 since=min(log.committed_at for log in membership))


def _department_change(logs, snapshots, departments, fields):
    related = [snapshots[log.id] for log in logs if log.id in snapshots]
    primary_before, primary_after = fields.get('primary_department_id', (None, None))
    if not related and 'primary_department_id' not in fields:
        return None

    def display(relations, primary):
        items = {key: label for key, label in relations.items() if label != '归属已失效'}
        if primary and (not relations or primary in items):
            items[primary] = '主部门'
        ordered = sorted(items, key=lambda key: (items[key] != '主部门', departments.get(key, key), key))
        return [{'id': key, 'name': departments.get(key, key), 'primary': items[key] == '主部门'} for key in ordered]

    previous, latest = (related[0][0], related[-1][1]) if related else ({}, {})
    before, after = display(previous, primary_before), display(latest, primary_after)
    if before == after:
        return None
    return {'field': 'departments', 'before': before, 'after': after}


def _business_fields(logs):
    fields = {}
    created = False
    for log in logs:
        before, after = log.before_data or {}, log.after_data or {}
        if log.object_type == 'membership':
            old, new = _relation_values(before), _relation_values(after)
            for department_id in sorted(old.keys() | new.keys()):
                if old.get(department_id) != new.get(department_id):
                    _merge_value(fields, 'membership:' + department_id,
                                 old.get(department_id), new.get(department_id))
            continue
        created |= log.before_data is None
        for field in before.keys() | after.keys():
            if field not in TECHNICAL_FIELDS and before.get(field) != after.get(field):
                _merge_value(fields, field, before.get(field), after.get(field))

    return created, {key: pair for key, pair in fields.items() if pair[0] != pair[1]}


def publication_batches(logs):
    batches = defaultdict(list)
    for log in logs:
        publication = log.publication_id or ((log.job_id, log.committed_at) if log.job_id else log.id)
        batches[(publication, log.object_id)].append(log)
    return batches


def visible_record_ids(logs):
    ids = []
    for batch in publication_batches(log for log in logs if log.source == 'feishu').values():
        created, fields = _business_fields(batch)
        if created or fields:
            ids.append(batch[-1].id)
    return ids


def historical_object_name(logs):
    for log in reversed(logs):
        for name in (log.object_name, (log.after_data or {}).get('name'), (log.before_data or {}).get('name')):
            if isinstance(name, str) and name.strip():
                return name
    return None


def _record(logs, object_type, jobs, names, departments, executors, snapshots):
    created, fields = _business_fields(logs)
    differences = []
    for field, (before, after) in sorted(fields.items()):
        item = {'field': field, 'before': before, 'after': after}
        if field in {'parent_id', 'primary_department_id'}:
            item.update(before=departments.get(before, before), after=departments.get(after, after))
        differences.append(item)
    if not differences and not created:
        return None

    last = logs[-1]
    before_status, after_status = fields.get('status', (None, None))
    if created:
        action = 'create'
    elif (before_status, after_status) == ('active', 'inactive'):
        action = 'deactivate'
    elif (before_status, after_status) == ('inactive', 'active'):
        action = 'reactivate'
    else:
        action = 'update'
    job = jobs.get(last.job_id)
    source = last.sync_source or (job.type if job else None)
    executor = executors.get(job.id) if job else {'name': '系统', 'avatar_url': None, 'is_user': False}
    actor_name = last.executor_name or executor['name']
    return {
        'id': last.id, 'object_type': object_type, 'object_id': last.object_id,
        'object_name': historical_object_name(logs) or names.get(last.object_id) or last.object_id,
        'source': source if source in SYNC_SOURCES else None, 'action': action,
        'actor': actor_name,
        'actor_avatar_url': executor['avatar_url'] if actor_name == executor['name'] else None,
        'actor_is_user': executor['is_user'],
        'job_id': last.job_id, 'event_id': last.event_id,
        'committed_at': utc_datetime(last.committed_at), 'changes': differences,
        'department_change': _department_change(logs, snapshots, departments, fields) if object_type == 'employee' else None,
        'raw_records': [{'id': log.id, 'object_type': log.object_type, 'before': log.before_data, 'after': log.after_data} for log in logs],
    }


def _present_changes(db, records, object_type):
    if not records:
        return
    labels = field_labels(db, object_type)
    identifiers = set()
    for record in records:
        for change in record['changes'] + ([record['department_change']] if record['department_change'] else []):
            field = change['field']
            change['label'] = labels.get(field, field)
            if field == 'seat_names':
                change['label'] = labels.get(field, '席位')
            if field == 'email':
                for raw in record['raw_records']:
                    before, after = raw['before'] or {}, raw['after'] or {}
                    if 'enterprise_email' in (after.get('field_readability') or {}):
                        label = labels.get('enterprise_email', '企业邮箱')
                        legacy = before.get('email') and 'enterprise_email' not in (before.get('field_readability') or {})
                        change['label'] = f'工作邮箱 → {label}' if legacy else label
                        break
            for side in ('before', 'after'):
                value = change[side]
                if field == 'leader_user_id' and isinstance(value, str):
                    identifiers.add(value)
                elif field == 'leaders' and isinstance(value, list):
                    identifiers.update(item['user_id'] for item in value if isinstance(item, dict)
                                       and isinstance(item.get('user_id'), str))
    if not identifiers:
        return
    rows = db.execute(select(Employee.id, Employee.feishu_user_id, Employee.name, Employee.avatar_url).where(
        (Employee.id.in_(identifiers)) | (Employee.feishu_user_id.in_(identifiers))
    )).all()
    summaries = {row.id: {'name': row.name, 'avatar_url': row.avatar_url} for row in rows}
    summaries.update({row.feishu_user_id: {'name': row.name, 'avatar_url': row.avatar_url} for row in rows})
    for record in records:
        for change in record['changes']:
            for side in ('before', 'after'):
                value = change[side]
                if change['field'] == 'leader_user_id' and isinstance(value, str) and value in summaries:
                    change[side + '_person'] = summaries[value]
                elif change['field'] == 'leaders' and isinstance(value, list):
                    record.setdefault('leader_people', {}).update({
                        item['user_id']: summaries[item['user_id']] for item in value
                        if isinstance(item, dict) and isinstance(item.get('user_id'), str) and item['user_id'] in summaries
                    })


def organization_changes(db, *, object_type, object_id=None, event_id=None, record_id=None, keyword=None, source=None,
                         action=None, actor=None, committed_after=None, committed_before=None,
                         view='all', page=1, page_size=20):
    kinds = ('employee', 'membership') if object_type == 'employee' else ('department',)
    stmt = select(ChangeLog).where(ChangeLog.source == 'feishu', ChangeLog.object_type.in_(kinds))
    if record_id is not None:
        target = db.get(ChangeLog, record_id)
        if target is None or target.source != 'feishu' or target.object_type not in kinds:
            return {'data': [], 'meta': {'total': 0, 'page': page, 'page_size': page_size}}
        stmt = stmt.where(ChangeLog.object_id == target.object_id)
        if target.publication_id:
            stmt = stmt.where(ChangeLog.publication_id == target.publication_id)
            if target.job_id is not None:
                stmt = stmt.where(ChangeLog.job_id == target.job_id)
        elif target.job_id:
            # 发布标识上线前，使用同任务、同提交时间的历史归并规则。
            stmt = stmt.where(ChangeLog.job_id == target.job_id, ChangeLog.committed_at == target.committed_at,
                              or_(ChangeLog.publication_id.is_(None), ChangeLog.publication_id == ''))
        else:
            stmt = stmt.where(ChangeLog.id == target.id)
    if object_id:
        stmt = stmt.where(ChangeLog.object_id == object_id)
    if event_id:
        stmt = stmt.where(ChangeLog.event_id == event_id)
    if committed_after:
        stmt = stmt.where(ChangeLog.committed_at >= committed_after)
    if committed_before:
        stmt = stmt.where(ChangeLog.committed_at <= committed_before)

    batches = publication_batches(db.scalars(stmt.order_by(ChangeLog.committed_at, ChangeLog.id)))

    model = Employee if object_type == 'employee' else Department
    object_ids = {key[1] for key in batches}
    names = dict(db.execute(select(model.id, model.name).where(model.id.in_(object_ids))).all()) if object_ids else {}
    department_query = select(Department.id, Department.name)
    snapshots = {}
    if record_id is None:
        if object_type == 'employee':
            snapshots = _membership_snapshots(db, object_ids)
    else:
        record_logs = next((logs for logs in batches.values() if logs[-1].id == record_id), [])
        if object_type == 'employee':
            snapshots = _record_membership_snapshots(db, record_logs)
        department_ids = {identifier for before, after in snapshots.values() for identifier in before.keys() | after.keys()}
        for log in record_logs:
            for value in (log.before_data or {}, log.after_data or {}):
                department_ids.update(_relation_values(value) if log.object_type == 'membership' else
                                      (value[key] for key in ('parent_id', 'primary_department_id') if value.get(key)))
        department_query = department_query.where(Department.id.in_(department_ids))
    departments = dict(db.execute(department_query).all())
    job_ids = {log.job_id for logs in batches.values() for log in logs if log.job_id}
    jobs = {job.id: job for job in db.scalars(select(SyncJob).where(SyncJob.id.in_(job_ids)))} if job_ids else {}
    actor_names = {actor: _executor(db, actor) for actor in {job.requested_by for job in jobs.values()}}
    executors = {job.id: actor_names[job.requested_by] for job in jobs.values()}

    rows = []
    for logs in batches.values():
        if record_id is not None and logs[-1].id != record_id:
            continue
        record = _record(logs, object_type, jobs, names, departments, executors, snapshots)
        if not record:
            continue
        if (source and record['source'] != source) or (action and record['action'] != action):
            continue
        if actor and actor.casefold() not in record['actor'].casefold():
            continue
        if keyword and not any(keyword.casefold() in str(record[key]).casefold() for key in ('object_name', 'object_id')):
            continue
        rows.append(record)
    rows.sort(key=lambda row: (row['committed_at'], row['id']), reverse=True)

    if view == 'grouped':
        groups = {}
        for row in rows:
            group = groups.setdefault(row['object_id'], {
                'object_id': row['object_id'], 'object_name': row['object_name'], 'total': 0, 'records': [],
            })
            group['total'] += 1
            if len(group['records']) < 5:
                group['records'].append(row)
        rows = list(groups.values())
    start = (page - 1) * page_size
    result = rows[start:start + page_size]
    if object_type == 'employee':
        if view == 'grouped':
            protected = protect_employee_history(db, [{**group, 'object_type': object_type} for group in result])
            for group, safe in zip(result, protected):
                group['records'] = safe['records']
        else:
            result = protect_employee_history(db, result)
    records = [record for group in result for record in group['records']] if view == 'grouped' else result
    event_ids = {record['event_id'] for record in records if record['event_id']}
    if event_ids:
        methods = dict(db.execute(select(EventInbox.event_id,
            EventInbox.payload['processing']['method'].as_string()).where(EventInbox.event_id.in_(event_ids))).all())
        for record in records:
            record['event_method'] = methods.get(record['event_id'])
    _present_changes(db, records, object_type)
    return {'data': result, 'meta': {'total': len(rows), 'page': page, 'page_size': page_size}}
