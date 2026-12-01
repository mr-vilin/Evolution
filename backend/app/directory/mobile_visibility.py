"""按当前人员手机号可读性过滤返回给调用方的历史记录副本。"""
from sqlalchemy import or_, select

from app.persistence.models import Employee


def employees_without_visible_mobile(db, identifiers):
    ids = set(identifiers)
    if not ids:
        return set()
    visible, restricted = set(), set()
    for local_id, user_id, state in db.execute(select(
            Employee.id, Employee.feishu_user_id, Employee.field_readability['mobile'].as_string()
    ).where(or_(Employee.id.in_(ids), Employee.feishu_user_id.in_(ids)))):
        target = visible if state == 'readable' else restricted
        target.update((local_id, user_id))
    return ids.difference(visible) | (ids & restricted)


def hide_mobile(value):
    if isinstance(value, list):
        return [hide_mobile(item) for item in value]
    if not isinstance(value, dict):
        return value
    hidden = {'mobile'}
    if value.get('field') == 'mobile':
        hidden.update(('before', 'after'))
    result = dict(value)
    for key, item in value.items():
        if key in hidden:
            result[key] = None
        elif key != 'field_readability':
            result[key] = hide_mobile(item)
    return result


def protect_employee_history(db, records):
    hidden = employees_without_visible_mobile(db, (row['object_id'] for row in records
                                                  if row['object_type'] == 'employee'))
    return [hide_mobile(row) if row['object_type'] == 'employee' and row['object_id'] in hidden else row
            for row in records]
