"""查询事件详情引用的本地目录资料。"""
from sqlalchemy import or_, select

from app.persistence.models import Department, Employee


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
    subject = people['user_id'].get(event.object_id, {}) if event.event_type.startswith('contact.user.') else {}
    return {'object_name': subject.get('name') or department_name, 'object_avatar_url': subject.get('avatar_url'),
            'people': people}
