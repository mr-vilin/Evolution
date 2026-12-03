"""管理端部门资料与实时群信息的独立读取入口。"""
from sqlalchemy import select

from app.persistence.models import Department, Employee


def local_people(db, identifiers):
    rows = db.scalars(select(Employee).where(Employee.feishu_user_id.in_(identifiers))) if identifiers else []
    return {row.feishu_user_id: {'user_id': row.feishu_user_id, 'name': row.name, 'avatar_url': row.avatar_url}
            for row in rows}


def person_reference(identifier):
    return {'user_id': identifier, 'name': identifier, 'avatar_url': None}


def department_details(runtime, department_id):
    with runtime.sessions.begin() as db:
        data, meta = runtime.reads.get_department_in_session(db, department_id)
        if data is None:
            return None, meta
        row = db.get(Department, department_id)
        leaders = row.leaders
        if leaders is None:
            leaders = [{'user_id': row.leader_user_id, 'leader_type': 1}] if row.leader_user_id else []
        people = local_people(db, [item['user_id'] for item in leaders])
        parent = db.get(Department, row.parent_id) if row.parent_id else None
        if row.is_root:
            status = 'not_applicable'
        elif row.chat_id is None:
            status = 'pending_sync'
        else:
            status = 'bound' if row.chat_id else 'not_set'
        return {**data, 'feishu_department_id': row.feishu_department_id,
                'parent_name': ('本组织' if parent.is_root else parent.name) if parent else None,
                'leaders_collected': row.leaders is not None,
                'leaders': [{**people.get(item['user_id'], person_reference(item['user_id'])), **item}
                            for item in leaders],
                'chat_id': row.chat_id or None, 'chat_status': status}, meta


def live_chat(sessions, api, chat_id):
    chat = api.chat(chat_id)
    owner = None
    identifier = chat.get('owner_id')
    if identifier:
        with sessions() as db:
            owner = local_people(db, [identifier]).get(identifier)
        if owner is None:
            owner = person_reference(identifier)
            try:
                raw = api.detail('user', identifier)
                owner.update(name=raw.get('name') or identifier, avatar_url=(raw.get('avatar') or {}).get('avatar_72'))
            except RuntimeError:
                pass
    return {'chat_id': chat_id, 'chat_name': chat.get('name') or None, 'chat_owner': owner}
