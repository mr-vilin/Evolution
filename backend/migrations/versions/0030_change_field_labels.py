"""为成员和部门分别写入初始变更字段名称。"""
import json

from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0030_change_field_labels'
down_revision = '0029_department_details'
branch_labels = None
depends_on = None

COMMON = {'name': '名称', 'status': '状态'}
EMPLOYEE = {
    **COMMON, 'leader_user_id': '直属上级', 'primary_department_id': '主部门', 'departments': '部门',
    'job_title': '职位', 'employee_no': '员工编号', 'email': '电子邮箱', 'mobile': '手机号',
    'avatar_url': '头像', 'join_time': '入职时间', 'employee_type_name': '员工类型',
    'permission_role_name': '权限角色', 'store_attribute_id': '门店属性 ID', 'store_attribute_name': '门店属性',
    'is_frozen': '账号冻结', 'is_resigned': '离职状态', 'is_activated': '账号激活', 'is_exited': '退出企业',
    'is_unjoin': '未加入', 'feishu_user_id': '飞书用户 ID', 'open_id': '飞书开放 ID',
    'department_ids': '所属部门', 'orders': '部门归属及主部门', 'custom_attrs': '自定义字段',
    'dotted_line_leader_user_ids': '虚线上级', 'user_id': '用户 ID',
}
DEPARTMENT = {
    **COMMON, 'parent_id': '上级部门', 'parent_department_id': '上级部门', 'leader_user_id': '主负责人',
    'leaders': '负责人名单', 'feishu_department_id': '飞书部门 ID', 'is_root': '组织根节点',
    'order': '同级部门排序', 'department_hrbps': '部门 HRBP',
}


def upgrade():
    for group, labels in [('employee', EMPLOYEE), ('department', DEPARTMENT)]:
        op.execute(sa.text(
            'INSERT INTO system_setting (setting_key, value) SELECT :key, :value FROM DUAL '
            'WHERE NOT EXISTS (SELECT 1 FROM system_setting WHERE setting_key = :key)'
        ).bindparams(key='change_field_labels.' + group, value=json.dumps(labels, ensure_ascii=False)))


def downgrade():
    # 旧应用忽略此命名空间，保留配置以免丢失管理员修改。
    if context.is_offline_mode():
        return
    # MySQL 会逐步提交 Alembic 版本，须在离开 0030 前执行后续迁移已有的证据检查。
    scripts = ScriptDirectory.from_config(context.config)
    target = context.get_revision_argument()
    if isinstance(target, str) and target.startswith('-'):
        # 0029 及更早的保护条件按原始相对参数判断。
        check_evidence = int(target[1:]) >= 5
    else:
        revision_target = scripts.get_revision(target)
        check_evidence = revision_target is None or revision_target.revision < '0020_tencent_history'
    if check_evidence:
        scripts.get_revision('0020_tencent_history').module.check_downgrade(target)
