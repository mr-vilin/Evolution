"""离职前的任职资料只供管理端展示，禁止用作当前归属和权限依据。"""
from collections import defaultdict

from sqlalchemy import func, select

from app.persistence.models import Department, Employee, EmployeeDepartment, EmployeeDepartureSnapshot as Snapshot

PROFILE_FIELDS = (
    'leader_user_id', 'employee_type_id', 'employee_type_name',
    'store_attribute_id', 'store_attribute_name', 'permission_role_id', 'permission_role_name',
)


def clean(value):
    if isinstance(value, str) and value.strip() not in ('', '-', 'null'):
        return value.strip()
    return None


def department_tree(db):
    return {row.id: (row.name, row.parent_id) for row in db.execute(
        select(Department.id, Department.name, Department.parent_id)
    )}


def freeze_departments(tree, relations, primary_id):
    """关系中的主部门须唯一且与人员资料一致，不能用第一个部门替代。"""
    departments = []
    for key in sorted(relations, key=lambda k: (k != primary_id, k)):
        path, seen = [], set()
        cursor = key
        while cursor and cursor not in seen:
            seen.add(cursor)
            name, parent = tree.get(cursor, (None, None))
            if not clean(name):
                break
            path.append(name)
            cursor = parent
        if path:
            departments.append({'id': key, 'name': path[0], 'path': path[::-1] if not cursor else [path[0]],
                                'is_root': key == '0'})
    if ([key for key, primary in relations.items() if primary] != [primary_id]
            or not any(d['id'] == primary_id for d in departments)):
        primary_id = None
    return primary_id, departments


def capture_departures(db, employees, direct, job_id, now):
    # 有些删除事件只确认失效，离职标志需下次回查。只在明确离职后向管理员展示。
    ids = {key for key, value in employees.items() if value.get('status') == 'inactive'}
    if direct and direct.model is Employee and direct.deactivate:
        ids.add(direct.fields['id'])
    if not ids:
        return
    people = list(db.scalars(select(Employee).where(Employee.id.in_(ids), Employee.status == 'active')))
    if not people:
        return
    tree = department_tree(db)
    relations = defaultdict(dict)
    for row in db.scalars(select(EmployeeDepartment).where(
            EmployeeDepartment.employee_id.in_(ids), EmployeeDepartment.is_active.is_(True))):
        relations[row.employee_id][row.department_id] = row.is_primary
    leaders = {row.leader_user_id for row in people if row.leader_user_id}
    names = dict(db.execute(select(Employee.id, Employee.name).where(Employee.id.in_(leaders))).all()) if leaders else {}
    context = db.info['organization_change_context']
    for person in people:
        primary, departments = freeze_departments(tree, relations[person.id], person.primary_department_id)
        profile = {field: clean(getattr(person, field)) for field in PROFILE_FIELDS}
        profile['leader_name'] = names.get(person.leader_user_id)
        db.add(Snapshot(employee_id=person.id, detected_at=now, source='publication',
                        publication_id=context['publication_id'], event_id=context['event_id'], job_id=job_id,
                        primary_department_id=primary, departments=departments,
                        job_title=clean(person.job_title), profile=profile))


def attach_departures(db, people):
    """只在管理员组织列表及成员详情中批量附加最近一次快照。"""
    resigned = {person['id']: person for person in people if person['account_status']['is_resigned']}
    if not resigned:
        return
    latest = select(func.max(Snapshot.id)).where(Snapshot.employee_id.in_(resigned)).group_by(Snapshot.employee_id)
    for row in db.scalars(select(Snapshot).where(Snapshot.id.in_(latest))):
        resigned[row.employee_id]['departure'] = {
            **{key: row.profile.get(key) for key in (*PROFILE_FIELDS, 'leader_name')},
            'primary_department_id': row.primary_department_id, 'departments': row.departments,
            'job_title': row.job_title, 'source': row.source, 'detected_at': row.detected_at.isoformat() + 'Z',
        }
