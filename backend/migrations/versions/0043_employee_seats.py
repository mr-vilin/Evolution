"""同步飞书人员席位名称，不从历史变更推测当前分配。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0043_employee_seats'
down_revision = '0042_svg_alerts'


def upgrade():
    op.add_column('employee', sa.Column(
        'seat_names', sa.JSON(none_as_null=True), nullable=True,
        comment='飞书用户席位名称列表，空数组表示未分配，空值表示未采集或不可读'))


def check_downgrade(source_revision):
    if context.is_offline_mode():
        raise RuntimeError('EMPLOYEE_SEATS_DOWNGRADE_REQUIRES_ONLINE_CHECK')
    if op.get_bind().scalar(sa.text('SELECT 1 FROM employee WHERE seat_names IS NOT NULL LIMIT 1')):
        raise RuntimeError('EMPLOYEE_SEATS_IN_USE')
    scripts = ScriptDirectory.from_config(context.config)
    steps = scripts.iterate_revisions(source_revision, context.get_revision_argument(), select_for_downgrade=True)
    if any(step.revision == down_revision for step in steps):
        # 按 0042 真正执行时的基准预检相对回退步数，避免先删列再被旧版保护拦截。
        scripts.get_revision(down_revision).module.check_downgrade()


def downgrade():
    check_downgrade(revision)
    op.drop_column('employee', 'seat_names')
