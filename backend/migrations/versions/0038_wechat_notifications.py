"""微信组件余量提醒与自动发货汇总。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0038_wechat_notifications"
down_revision = "0037_employee_departure"


def upgrade():
    for name, label in (("quick", "快速验证"), ("real_time", "实时验证")):
        op.add_column("wechat_miniprogram", sa.Column(
            f"{name}_threshold", mysql.INTEGER(unsigned=True), nullable=True,
            comment=f"{label}余量提醒阈值，空表示关闭"))
    op.add_column("wechat_miniprogram", sa.Column("quota_alerts", sa.JSON, nullable=True,
                  comment="各组件当前低余量事件的标识、首次余量及投递状态"))
    op.add_column("wechat_miniprogram", sa.Column("quota_check_at", sa.DateTime, nullable=True,
                  comment="下次允许检查组件余量的 UTC 时间，空表示立即检查"))
    op.add_column("wechat_shipping_run", sa.Column("notify_at", sa.DateTime, nullable=True,
                  comment="下次投递发货汇总的 UTC 时间，空表示无需投递"))
    op.create_index("idx_wx_run_notify", "wechat_shipping_run", ["notify_at", "appid"])


def check_downgrade(source_revision):
    if op.get_context().as_sql:
        raise RuntimeError("WECHAT_NOTIFY_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    db = op.get_bind()
    for sql in (
        "SELECT 1 FROM wechat_shipping_run WHERE notify_at IS NOT NULL LIMIT 1",
        "SELECT 1 FROM wechat_miniprogram WHERE quick_threshold IS NOT NULL OR real_time_threshold IS NOT NULL LIMIT 1",
        "SELECT 1 FROM system_setting WHERE setting_key='wechat_notification_webhook' LIMIT 1",
    ):
        if db.execute(sa.text(sql)).first():
            raise RuntimeError("WECHAT_NOTIFICATION_SETTINGS_IN_USE")
    # 跨多个版本回退时，先运行后续步骤的数据保护，再执行 MySQL 隐式提交的 DDL。
    scripts = ScriptDirectory.from_config(context.config)
    steps = {step.revision for step in scripts.iterate_revisions(
        source_revision, context.get_revision_argument(), select_for_downgrade=True)}
    if down_revision in steps and db.scalar(sa.text("SELECT 1 FROM employee_departure_snapshot LIMIT 1")):
        raise RuntimeError("DEPARTURE_SNAPSHOT_NOT_EMPTY")
    if "0035_wechat_miniprogram" in steps:
        scripts.get_revision("0035_wechat_miniprogram").module.check_downgrade(source_revision)


def downgrade():
    check_downgrade(revision)
    op.drop_index("idx_wx_run_notify", table_name="wechat_shipping_run")
    op.drop_column("wechat_shipping_run", "notify_at")
    for column in ("quota_check_at", "quota_alerts", "quick_threshold", "real_time_threshold"):
        op.drop_column("wechat_miniprogram", column)
