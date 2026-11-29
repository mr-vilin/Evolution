"""保存首次收到的飞书通讯录事件正文，生成管理端字段差异。"""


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
                        item[side] = attrs[identifier]
                changes.append(item)
    return {'format_version': 2, 'original_values': True, 'header': {k: header[k] for k in
            ('event_id', 'event_type', 'app_id', 'tenant_key', 'create_time') if k in header},
            'event': body, 'changed_fields': fields, 'custom_changes': changes}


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
