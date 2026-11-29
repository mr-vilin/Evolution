"""在已锁定的数据集内解释通讯录事件。证据不足时交给详情采集器。"""
from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
import json

from sqlalchemy import select

from app.feishu.event_history import MASK
from app.persistence.models import Department, Employee, EventInbox, SystemSetting
from app.sync.collector import Candidate


def milliseconds(value):
    return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000)


def event_clock_key(event):
    kind = event.event_type.split('.')[1]
    digest = sha256(event.object_id.encode()).hexdigest()
    return f'contact_clock:{kind}:{digest}'


def remember_event(db, event, stamp):
    db.merge(SystemSetting(setting_key=event_clock_key(event),
                           value=json.dumps([stamp, event.event_id])))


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
    rows = db.scalars(select(Employee.id).where(Employee.open_id == value).limit(2)).all()
    if len(rows) != 1:
        raise ValueError
    return rows[0]


def event_update(db, event, state, now):
    payload = event.payload
    if payload.get('format_version') != 2 or event.event_type == 'contact.scope.updated_v3':
        return None
    kind = 'department' if '.department.' in event.event_type else 'employee'
    model = Department if kind == 'department' else Employee
    object_id = event.object_id
    row = db.get(model, object_id)
    stamp_text = str(payload['header'].get('create_time', ''))
    if not stamp_text.isascii() or not stamp_text.isdigit() or len(stamp_text) > 13:
        return None
    stamp = int(stamp_text)
    if not 0 < stamp <= milliseconds(now):
        return None
    clock = db.get(SystemSetting, event_clock_key(event))
    previous_before = {}
    if clock:
        last_stamp, last_id = json.loads(clock.value)
        if stamp <= last_stamp:
            return None
        previous = db.get(EventInbox, last_id)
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
        if not row or object_id == '0' or not inactive and not event.event_type.endswith('deleted_v3'):
            return None
        update.deactivate = True
        update.fields = {'id': object_id, 'status': 'inactive'}
        if model is Employee:
            update.fields.update({key: status[key] for key in ('is_exited', 'is_resigned')
                                  if isinstance(status.get(key), bool)})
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
    if not fields or fields - allowed:
        return None
    for field in fields:
        if field not in before or field not in after or after[field] == MASK:
            return None
        old, new = before[field], after[field]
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
