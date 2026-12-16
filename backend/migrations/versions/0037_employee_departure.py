"""员工离职前任职快照。历史还原单独执行。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = "0037_employee_departure"
down_revision = "0036_wechat_db_conventions"


def upgrade():
    op.create_table(
        "employee_departure_snapshot",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True,
                  comment="离职任职快照自增标识"),
        sa.Column("employee_id", sa.String(191), nullable=False,
                  comment="离职员工稳定标识"),
        sa.Column("publication_id", sa.String(32), nullable=False,
                  comment="本次任职结束的组织同步事务标识"),
        sa.Column("detected_at", sa.DateTime, nullable=False,
                  comment="同步检测到任职结束的UTC时间，非人事离职日期"),
        sa.Column("source", sa.String(16), nullable=False,
                  comment="任职信息来源：publication 同步留存，history 变更日志还原"),
        sa.Column("job_id", sa.String(191), nullable=True,
                  comment="关联的同步任务标识，事件直接发布时可为空"),
        sa.Column("event_id", sa.String(191), nullable=True,
                  comment="关联的飞书事件标识，非事件同步时为空"),
        sa.Column("primary_department_id", sa.String(191), nullable=True,
                  comment="离职前主部门标识，无法确认时为空"),
        sa.Column("departments", sa.JSON, nullable=False,
                  comment="离职前有效部门的标识、名称和当时的路径，空数组表示无可用记录"),
        sa.Column("job_title", sa.String(255), nullable=True,
                  comment="离职前最后记录的职务，未设置或无法确认时为空"),
        sa.Column("profile", sa.JSON, nullable=False,
                  comment="离职前直属上级、成员类型、门店属性和权限角色的标识和展示名称，仅供历史展示"),
        sa.Column("create_time", sa.DateTime, server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False,
                  comment="快照创建UTC时间"),
        sa.Column("update_time", sa.DateTime, server_default=sa.text('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), nullable=False,
                  comment="快照最后更新UTC时间"),
        sa.UniqueConstraint("employee_id", "publication_id", name="uk_employee_id_publication_id"),
        sa.Index("idx_employee_id_id", "employee_id", "id"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_general_ci",
        comment="员工离职前任职快照，仅供管理员查阅",
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("DEPARTURE_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    if op.get_bind().execute(sa.text("SELECT 1 FROM employee_departure_snapshot LIMIT 1")).first():
        raise RuntimeError("DEPARTURE_SNAPSHOT_NOT_EMPTY")
    # 跨版本降级先执行旧版数据保护，避免 MySQL 提前提交删表 DDL。
    scripts = ScriptDirectory.from_config(context.config)
    steps = scripts.iterate_revisions(revision, context.get_revision_argument(), select_for_downgrade=True)
    if any(step.revision == "0035_wechat_miniprogram" for step in steps):
        scripts.get_revision("0035_wechat_miniprogram").module.check_downgrade(revision)
    op.drop_table("employee_departure_snapshot")
