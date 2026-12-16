"""查询事件详情引用的本地目录资料。"""
from sqlalchemy import or_, select

from app.persistence.models import Department, Employee, FeishuConnection


def event_custom_labels(db, body, labels):
    """按事件两侧的完整快照补充名称，不覆盖管理员显式配置的字段标签。"""
    identifiers = set()
    for side in ('old_object', 'object'):
        obj = body.get(side)
        attrs = obj.get('custom_attrs') if isinstance(obj, dict) else None
        if isinstance(attrs, list):
            identifiers.update(item['id'] for item in attrs
                               if isinstance(item, dict) and isinstance(item.get('id'), str))
    if not identifiers:
        return labels
    connection = db.get(FeishuConnection, 1)
    mappings = connection.custom_attrs or {} if connection else {}
    result = dict(labels)
    for key, default in (('store_attribute', '门店属性'), ('permission_role', '权限角色')):
        identifier = mappings.get(key)
        if isinstance(identifier, str) and identifier in identifiers:
            result.setdefault(f'custom_attrs.{identifier}', labels.get(f'{key}_name', default))
    return result


def _department_memberships(obj):
    if not isinstance(obj, dict):
        return None

    orders = obj.get('orders')
    primary_flags = {}
    if isinstance(orders, list):
        for item in orders:
            identifier = item.get('department_id') if isinstance(item, dict) else None
            if isinstance(identifier, str) and identifier:
                primary_flags[identifier] = primary_flags.get(identifier, False) or item.get('is_primary_dept') is True

    ids = obj.get('department_ids')
    if isinstance(ids, list) and all(isinstance(identifier, str) and identifier for identifier in ids):
        return {identifier: primary_flags.get(identifier, False) for identifier in ids}
    if primary_flags or orders == []:
        return primary_flags
    return None


def _department_change(db, event_type, body):
    created = event_type == 'contact.user.created_v3'
    before = None if created else _department_memberships(body.get('old_object'))
    after = _department_memberships(body.get('object'))
    if before == after or (before is None and (not created or not after)):
        return None

    identifiers = (before or {}).keys() | (after or {}).keys()
    if not identifiers:
        return None
    names = {identifier: name for identifier, name in db.execute(
        select(Department.feishu_department_id, Department.name).where(Department.feishu_department_id.in_(identifiers))
    ) if identifier in identifiers}

    def display(memberships):
        items = [{'id': identifier, 'name': names.get(identifier, identifier), 'primary': primary}
                 for identifier, primary in (memberships or {}).items()]
        return sorted(items, key=lambda item: (not item['primary'], item['name'], item['id']))

    return {'before': display(before), 'after': display(after)}


def event_directory(db, event):
    user_ids, open_ids = set(), set()

    def add(target, value):
        if isinstance(value, str) and value:
            target.add(value)

    department_name = None
    if event.event_type.startswith('contact.user.'):
        add(user_ids, event.object_id)
    elif event.event_type.startswith('contact.department.'):
        department_name = db.scalar(select(Department.name).where(
            Department.feishu_department_id == event.object_id))

    body = event.payload.get('event') or {}
    for side in ('old_object', 'object'):
        obj = body.get(side)
        if not isinstance(obj, dict):
            continue
        add(user_ids, obj.get('user_id'))
        add(open_ids, obj.get('open_id'))
        add(open_ids, obj.get('leader_user_id'))
        add(user_ids, obj.get('leader_user_id'))
        for field in ('leaders', 'department_hrbps', 'dotted_line_leader_user_ids'):
            entries = obj.get(field)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict):
                    add(open_ids, entry.get('leaderID') or entry.get('leader_id') or entry.get('open_id'))
                    add(user_ids, entry.get('user_id'))
                else:
                    add(open_ids, entry)

    people = {'user_id': {}, 'open_id': {}}
    if user_ids or open_ids:
        rows = db.execute(select(Employee.feishu_user_id, Employee.open_id, Employee.name, Employee.avatar_url)
                          .where(or_(Employee.feishu_user_id.in_(user_ids), Employee.open_id.in_(open_ids))))
        for user_id, open_id, name, avatar in rows:
            person = {'name': name, 'avatar_url': avatar}
            if user_id in user_ids:
                people['user_id'][user_id] = person
            if open_id in open_ids:
                people['open_id'][open_id] = person
    is_member = event.event_type.startswith('contact.user.')
    subject = people['user_id'].get(event.object_id, {}) if is_member else {}
    return {'object_name': subject.get('name') or department_name, 'object_avatar_url': subject.get('avatar_url'),
            'people': people, 'department_change': _department_change(db, event.event_type, body) if is_member else None}
