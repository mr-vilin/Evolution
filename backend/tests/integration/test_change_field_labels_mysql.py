"""在隔离 MySQL 中验证默认字段名与管理员修改跨升级保留。"""
import json

from alembic import command
from sqlalchemy.orm import sessionmaker
from sqlalchemy import delete

from app.persistence.models import SystemSetting


def test_upgrade_seeds_only_missing_groups(migration_database):
    engine, config = migration_database
    mysql_sessions = sessionmaker(engine)
    command.upgrade(config, 'head')
    member = 'change_field_labels.employee'
    department = 'change_field_labels.department'
    for saved in (None, {}, {'name': '自定名称'}):
        command.downgrade(config, '0029_department_details')
        try:
            with mysql_sessions.begin() as db:
                db.execute(delete(SystemSetting).where(SystemSetting.setting_key.in_([member, department])))
                if saved is not None:
                    db.add(SystemSetting(setting_key=member, value=json.dumps(saved)))
        finally:
            command.upgrade(config, 'head')
        with mysql_sessions() as db:
            employee_labels = json.loads(db.get(SystemSetting, member).value)
            department_labels = json.loads(db.get(SystemSetting, department).value)
            if saved is None:
                assert employee_labels['leader_user_id'] == '直属上级'
                assert employee_labels['email'] == '电子邮箱'
            else:
                assert employee_labels == saved
            assert department_labels['leader_user_id'] == '主负责人'
            assert department_labels['leaders'] == '负责人名单'
            assert 'chat_id' not in department_labels
