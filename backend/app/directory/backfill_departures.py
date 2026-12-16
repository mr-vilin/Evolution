"""从飞书同步变更日志还原本次离职前任职资料。默认只读且只输出汇总。"""
import argparse
import json
from collections import defaultdict

from sqlalchemy import inspect, select, text

from app.config import get_settings
from app.directory.departures import PROFILE_FIELDS, clean, department_tree, freeze_departments
from app.persistence.database import create_mysql_engine, database_ready, session_factory
from app.persistence.models import ChangeLog, DatasetState, Employee, EmployeeDepartureSnapshot as Snapshot


def last_departure(logs):
    """按发布顺序合并稀疏变更。明确清空的字段不能向前寻找旧值。"""
    fields, transition = {}, None
    memberships = {}
    for log in logs:
        before, after = log.before_data or {}, log.after_data or {}
        if log.object_type == 'membership':
            memberships.setdefault(log.publication_id, before.get('relations'))
            continue
        if after.get('status') == 'active' and before.get('status') != 'active':
            fields, transition = {}, None
        if after.get('status') == 'inactive' and before.get('status') == 'active':
            transition = (log, {**fields, **before})
        fields.update({key: after[key] for key in (*PROFILE_FIELDS, 'job_title', 'primary_department_id')
                       if key in after})
    if not transition or not transition[0].publication_id:
        return None
    log, facts = transition
    relations = {}
    for item in memberships.get(log.publication_id) or []:
        if (not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], str)
                or type(item[1]) is not bool or type(item[2]) is not bool):
            relations = {}
            break
        if item[2]:
            relations[item[0]] = item[1]
    return log, facts, relations


def reconstruct(db, ids):
    if not ids:
        return
    histories = defaultdict(list)
    for log in db.scalars(select(ChangeLog).where(
            ChangeLog.source == 'feishu', ChangeLog.object_id.in_(ids),
            ChangeLog.object_type.in_(('employee', 'membership'))).order_by(ChangeLog.id)):
        histories[log.object_id].append(log)
    transitions = [cut for logs in histories.values() if (cut := last_departure(logs))]
    if not transitions:
        return

    # 按变更自增序倒推部门树，同时撤销与离职同次发布的改名和调动。
    tree = department_tree(db)
    earliest = min(cut[0].id for cut in transitions)
    publications = {cut[0].publication_id for cut in transitions}
    changes = list(db.scalars(select(ChangeLog).where(
        ChangeLog.source == 'feishu', ChangeLog.object_type == 'department',
        (ChangeLog.id >= earliest) | ChangeLog.publication_id.in_(publications)
    ).order_by(ChangeLog.id)))
    for log, facts, relations in sorted(transitions, key=lambda cut: cut[0].id, reverse=True):
        while changes and (changes[-1].id > log.id or changes[-1].publication_id == log.publication_id):
            change = changes.pop()
            before, after = change.before_data, change.after_data or {}
            if not before:
                tree.pop(change.object_id, None)
                continue
            name, parent = tree.get(change.object_id, (None, None))
            tree[change.object_id] = (before.get('name') if 'name' in after else name,
                                      before.get('parent_id') if 'parent_id' in after else parent)
        primary, departments = freeze_departments(tree, relations, facts.get('primary_department_id'))
        profile = {key: clean(facts.get(key)) for key in PROFILE_FIELDS}
        title = clean(facts.get('job_title'))
        if departments or title or any(profile.values()):
            yield Snapshot(employee_id=log.object_id, publication_id=log.publication_id,
                           job_id=log.job_id, event_id=log.event_id, detected_at=log.committed_at,
                           source='history', primary_department_id=primary, departments=departments,
                           job_title=title, profile=profile)


def backfill(db, *, apply=False, expected_version=None):
    stmt = select(DatasetState).where(DatasetState.id == 1)
    state = db.scalar(stmt.with_for_update() if apply else stmt)
    if not state or state.initialization_status != 'complete':
        raise RuntimeError('INITIALIZATION_INCOMPLETE')
    if apply and expected_version != state.data_version:
        raise RuntimeError('DATA_VERSION_CHANGED')
    ids = set(db.scalars(select(Employee.id).where(Employee.is_resigned.is_(True))))
    existing = set()
    if apply or inspect(db.connection()).has_table(Snapshot.__tablename__):
        existing = set(db.scalars(select(Snapshot.employee_id).where(Snapshot.employee_id.in_(ids))))
    rows = list(reconstruct(db, ids - existing))
    result = dict(data_version=state.data_version, resigned=len(ids), existing=len(existing), candidates=len(rows),
                  primary_department=sum(bool(row.primary_department_id) for row in rows),
                  job_title=sum(bool(row.job_title) for row in rows),
                  both=sum(bool(row.primary_department_id and row.job_title) for row in rows),
                  written=0)
    if apply and rows:
        for offset in range(0, len(rows), 100):
            db.add_all(rows[offset:offset + 100])
            db.flush()
        state.data_version += 1
        result.update(written=len(rows), data_version=state.data_version)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-version', type=int)
    args = parser.parse_args()
    if args.apply and args.expected_version is None:
        parser.error('写入前必须提供预览返回的 --expected-version')
    engine = create_mysql_engine(get_settings().database_url)
    try:
        if args.apply:
            database_ready(engine)
        with session_factory(engine).begin() as db:
            if not args.apply:
                db.execute(text('SET TRANSACTION READ ONLY'))
            report = backfill(db, apply=args.apply, expected_version=args.expected_version)
        print(json.dumps(report))
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
