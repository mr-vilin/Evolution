"""在已锁定的数据集内解释通讯录事件。证据不足时交给详情采集器。"""
from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
import json

from sqlalchemy import select

from app.persistence.models import Department, Employee, EmployeeDepartment, EventInbox, SystemSetting
from app.sync.collector import Candidate


def milliseconds(value):
    return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000)


def event_clock_key(kind, identifier):
    digest = sha256(identifier.encode()).hexdigest()
    return f'contact_clock:{kind}:{digest}'


def remember_event(db, kind, identifier, stamp, event_id=None):
    db.merge(SystemSetting(setting_key=event_clock_key(kind, identifier),
                           value=json.dumps([stamp, event_id])))


@dataclass
class EventUpdate:
    candidate: Candidate
    fields: dict
    model: type
    kind: str
    stamp: int
    deactivate: bool = False


def mapped_leader(db, value):
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise ValueError
    rows = db.scalars(select(Employee).where(Employee.open_id == value).limit(2)).all()
    if len(rows) != 1 or rows[0].open_id != value:
        raise ValueError
    return rows[0].feishu_user_id


def memberships(obj):
    ids, orders = obj.get('department_ids'), obj.get('orders')
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        return None
    if not isinstance(orders, list) or not all(isinstance(item, dict) for item in orders):
        return None
    primary = [item.get('department_id') for item in orders if item.get('is_primary_dept') is True]
    if len(primary) != 1 or primary[0] not in ids:
        return None
    return set(ids), primary[0]


def prepare_memberships(db, update, row, before, after):
    old, new = memberships(before), memberships(after)
    if not old or not new:
        return False
    current = set(db.scalars(select(EmployeeDepartment.department_id).where(
        EmployeeDepartment.employee_id == row.id)))
    if (current, row.primary_department_id) not in (old, new):
        return False
    found = set(db.scalars(select(Department.id).where(Department.id.in_(new[0]), Department.status == 'active')))
    if found != new[0]:
        return False
    update.candidate.employees[row.id] = {
        'id': row.id, 'feishu_user_id': row.feishu_user_id, 'status': row.status,
        'department_ids': sorted(new[0]), 'primary_department_id': new[1],
    }
    return True


def preserve_detail_fields(db, event, candidate):
    """详情接口可能因权限只返回部分事实，不用缺失键清空已有资料。"""
    for (kind, identifier), provided in (candidate.detail_keys or {}).items():
        model = Department if kind == 'department' else Employee
        data = (candidate.departments if model is Department else candidate.employees).get(identifier)
        if not data:
            continue
        row = db.get(model, identifier)
        if row and row.id != identifier:
            raise ValueError('FEISHU_ID_MISMATCH')
        for field, source in [('job_title', 'job_title'), ('employee_no', 'employee_no'),
                              ('open_id', 'open_id'), ('leader_user_id', 'leader_user_id'),
                              ('permission_role_id', 'custom_attrs'), ('permission_role_name', 'custom_attrs'),
                              ('store_attribute_id', 'custom_attrs'), ('store_attribute_name', 'custom_attrs')]:
            if row and field in data and source not in provided:
                data[field] = getattr(row, field)
        if row and model is Employee:
            readability = dict(data.get('field_readability') or {})
            for field, value in readability.items():
                if field != 'mobile' and value != 'readable':
                    data[field] = getattr(row, field)
                    readability[field] = (row.field_readability or {}).get(field, value)
            data['field_readability'] = readability
        leader = data.get('leader_user_id')
        needs_leader = identifier == event.object_id and 'leader_user_id' in event.payload.get('changed_fields', [])
        if leader and not db.scalar(select(Employee.id).where(Employee.feishu_user_id == leader)) or (
                needs_leader and 'leader_user_id' not in provided):
            data['leader_user_id'] = row.leader_user_id if row else None
            candidate.pending.append((kind, identifier))
            candidate.pending_reasons[(kind, identifier)] = 'LEADER_UNRESOLVED'


def event_update(db, event, state, now):
    payload = event.payload
    if payload.get('format_version') != 2 or event.event_type == 'contact.scope.updated_v3':
        return None
    kind = 'department' if '.department.' in event.event_type else 'employee'
    model = Department if kind == 'department' else Employee
    object_id = event.object_id
    row = db.get(model, object_id)
    if row and row.id != object_id:
        return None
    stamp_text = str(payload['header'].get('create_time', ''))
    if not stamp_text.isascii() or not stamp_text.isdigit() or len(stamp_text) > 13:
        return None
    stamp = int(stamp_text)
    if not 0 < stamp <= milliseconds(now):
        return None
    clock = db.get(SystemSetting, event_clock_key(kind, object_id))
    previous_before = {}
    if clock:
        last_stamp, last_id = json.loads(clock.value)
        if stamp <= last_stamp:
            return None
        previous = db.get(EventInbox, last_id) if last_id else None
        if previous:
            previous_before = previous.payload.get('event', {}).get('old_object') or {}
    elif row and row.last_sync_at and stamp <= milliseconds(row.last_sync_at) + 999:
        return None
    barrier = db.get(SystemSetting, 'contact_last_snapshot_ms')
    if (barrier and stamp <= int(barrier.value)
            or state.last_full_sync_at and stamp <= milliseconds(state.last_full_sync_at) + 999):
        return None
    body = payload['event']
    after, before = body.get('object') or {}, body.get('old_object') or {}
    identity = 'open_department_id' if model is Department else 'user_id'
    if after.get(identity) != object_id or before.get(identity, object_id) != object_id:
        return None
    update = EventUpdate(Candidate(), {}, model, kind, stamp)
    status = after.get('status') or {}
    if not isinstance(status, dict):
        return None
    inactive = status.get('is_deleted') is True if model is Department else (
        status.get('is_resigned') is True or status.get('is_exited') is True)
    if event.event_type.endswith('deleted_v3') or inactive:
        lifecycle_flags = ('is_deleted',) if model is Department else ('is_resigned', 'is_exited')
        if (not row or object_id == '0'
                or not inactive and any(key in status for key in lifecycle_flags)):
            return None
        update.deactivate = True
        update.fields = {'id': object_id, 'status': 'inactive'}
        if model is Employee:
            update.fields.update({key: status[key] for key in ('is_exited', 'is_resigned')
                                  if isinstance(status.get(key), bool)})
            known = {key: 'readable' for key in ('is_exited', 'is_resigned') if key in update.fields}
            if after.get('mobile_visible') is False:
                update.fields['mobile'] = None
                known['mobile'] = 'unreadable'
            if known:
                update.fields['field_readability'] = {**(row.field_readability or {}), **known}
        return update
    fields = set(payload['changed_fields']) - {identity}
    if event.event_type.endswith('created_v3'):
        if row or model is Employee or object_id == '0':
            return None
        parent = after.get('parent_department_id')
        name = after.get('name')
        if (not isinstance(parent, str) or not parent or not db.get(Department, parent)
                or not isinstance(name, str) or not name.strip() or len(name) > 255
                or status.get('is_deleted') is not False):
            return None
        try:
            leader = mapped_leader(db, after.get('leader_user_id'))
        except ValueError:
            return None
        update.candidate.departments[object_id] = dict(id=object_id, feishu_department_id=object_id,
            parent_id=parent, name=name, status='active', sync_quality='complete', leader_user_id=leader)
        return update
    if not row or row.status != 'active' or row.sync_quality != 'complete':
        return None
    allowed = {'name', 'leader_user_id', 'parent_department_id' if model is Department else 'job_title'}
    if model is Employee and fields & {'department_ids', 'orders'}:
        if not prepare_memberships(db, update, row, before, after):
            return None
        fields -= {'department_ids', 'orders'}
        if not fields:
            return update
    if not fields or fields - allowed:
        return None
    for field in fields:
        if field not in before or field not in after:
            return None
        old, new = before[field], after[field]
        # 旧记录可能用占位文本保存类型异常的值，不能据此更新。
        if not payload.get('original_values') and '已脱敏' in (old, new):
            return None
        if field in previous_before and previous_before[field] == new:
            return None
        column = field
        if field == 'leader_user_id':
            try:
                old, new = mapped_leader(db, old), mapped_leader(db, new)
            except ValueError:
                return None
        elif field == 'parent_department_id':
            column = 'parent_id'
            if object_id == '0' or not isinstance(new, str) or not db.get(Department, new):
                return None
            ancestor = db.get(Department, new)
            seen = {object_id}
            while ancestor:
                if ancestor.id in seen:
                    return None
                seen.add(ancestor.id)
                ancestor = db.get(Department, ancestor.parent_id) if ancestor.parent_id else None
        elif not (field == 'job_title' and new is None):
            if not isinstance(new, str) or len(new) > 255 or field == 'name' and not new.strip():
                return None
        if getattr(row, column) not in (old, new):
            return None
        update.fields[column] = new
    update.fields['id'] = object_id
    return update
