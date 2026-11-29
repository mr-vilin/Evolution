"""飞书事件证据和管理端展示。通过白名单保护新增或未知字段。"""
from collections.abc import Mapping


MASK = '已脱敏'
IDENTIFIERS = {'user_id', 'open_id', 'open_department_id', 'department_id'}
TEXT = IDENTIFIERS | {'name', 'job_title', 'parent_department_id', 'leader_user_id'}
FLAGS = {'is_deleted', 'is_resigned', 'is_exited', 'is_frozen', 'is_activated', 'is_unjoin'}


def masked(value):
    if value is None or value == [] or value == {}:
        return value
    return MASK


def public_value(field, value):
    if field in TEXT and isinstance(value, str):
        return value
    if field == 'status' and isinstance(value, dict):
        return {k: v if k in FLAGS and isinstance(v, bool) else masked(v) for k, v in value.items()}
    if field == 'department_ids' and isinstance(value, list) and all(isinstance(v, str) for v in value):
        return value
    if field == 'orders' and isinstance(value, list):
        return [{k: v if (k == 'department_id' and isinstance(v, str)
                           or k == 'is_primary_dept' and isinstance(v, bool)) else masked(v)
                 for k, v in item.items()} if isinstance(item, dict) else masked(item) for item in value]
    if field == 'custom_attrs' and isinstance(value, list):
        return [{k: v if k == 'id' and isinstance(v, str) else masked(v)
                 for k, v in item.items()} if isinstance(item, dict) else masked(item) for item in value]
    return masked(value)


def comparable(field, value):
    if field == 'department_ids' and isinstance(value, list) and all(isinstance(v, str) for v in value):
        return sorted(value)
    key = {'custom_attrs': 'id', 'orders': 'department_id'}.get(field)
    if key and isinstance(value, list) and all(isinstance(v, dict) and isinstance(v.get(key), str) for v in value):
        return sorted(value, key=lambda item: item[key])
    return value


def custom_fields(value):
    if not isinstance(value, list):
        return None
    by_id = {}
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] in by_id:
            return None
        by_id[item['id']] = item
    return by_id


def evidence(header, body):
    objects = {}
    for key, value in body.items():
        if key in ('object', 'old_object') and isinstance(value, Mapping):
            objects[key] = {field: public_value(field, v) for field, v in value.items()}
        elif key in ('added', 'removed') and isinstance(value, dict):
            objects[key] = {
                group: [{f: public_value(f, v) for f, v in member.items()}
                        if isinstance(member, dict) else masked(member) for member in members]
                if group in ('users', 'departments') and isinstance(members, list) else masked(members)
                for group, members in value.items()
            }
        else:
            objects[key] = masked(value)
    after, before = body.get('object') or {}, body.get('old_object') or {}
    fields = [field for field in sorted(after.keys() | before.keys())
              if field not in before or field not in after
              or comparable(field, before[field]) != comparable(field, after[field])]
    changes = []
    if 'custom_attrs' in fields:
        old, new = custom_fields(before.get('custom_attrs')), custom_fields(after.get('custom_attrs'))
        if old is not None and new is not None and (old or new):
            for identifier in sorted(old.keys() | new.keys()):
                if old.get(identifier) == new.get(identifier):
                    continue
                item = {'field': 'custom_attrs.' + identifier}
                for side, attrs in [('before', old), ('after', new)]:
                    if identifier in attrs:
                        item[side] = public_value('custom_attrs', [attrs[identifier]])[0]
                changes.append(item)
    return {'format_version': 2, 'header': {k: header[k] for k in
            ('event_id', 'event_type', 'app_id', 'tenant_key', 'create_time') if k in header},
            'event': objects, 'changed_fields': fields, 'custom_changes': changes}


def event_detail(payload):
    if payload.get('format_version') != 2:
        stored = {k: v for k, v in payload.items() if k != 'processing'}
        return {'payload': stored, 'format_version': 1, 'changes': [], 'processing': payload.get('processing')}
    body = payload['event']
    before, after = body.get('old_object') or {}, body.get('object') or {}
    changes = []
    for field in payload['changed_fields']:
        if field == 'custom_attrs' and payload.get('custom_changes'):
            changes.extend(payload['custom_changes'])
            continue
        item = {'field': field}
        if field in before:
            item['before'] = before[field]
        if field in after:
            item['after'] = after[field]
        changes.append(item)
    return {'payload': {'header': payload['header'], 'event': body}, 'format_version': 2,
            'changes': changes, 'processing': payload.get('processing')}
