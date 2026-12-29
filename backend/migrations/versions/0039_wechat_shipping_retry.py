"""发货任务的重试时间与执行记录。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = "0039_wechat_shipping_retry"
down_revision = "0038_wechat_notifications"


def upgrade():
    op.add_column("wechat_shipping_run", sa.Column("retry_at", sa.DateTime, nullable=True,
                  comment="下次自动重试或人工补发的 UTC 时间，空表示未排队"))
    op.add_column("wechat_shipping_run", sa.Column("executions", sa.JSON, nullable=True,
                  comment="发货各轮触发方式、时间、脱敏结果及失败原因，空表示旧任务"))
    op.create_index("idx_wx_run_retry", "wechat_shipping_run", ["retry_at", "appid"])


def check_downgrade(source_revision):
    if op.get_context().as_sql:
        raise RuntimeError("WECHAT_RETRY_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    if op.get_bind().scalar(sa.text(
        "SELECT 1 FROM wechat_shipping_run WHERE retry_at IS NOT NULL OR executions IS NOT NULL LIMIT 1"
    )):
        raise RuntimeError("WECHAT_SHIPPING_RETRY_HISTORY_IN_USE")
    scripts = ScriptDirectory.from_config(context.config)
    steps = scripts.iterate_revisions(source_revision, context.get_revision_argument(), select_for_downgrade=True)
    if any(step.revision == down_revision for step in steps):
        scripts.get_revision(down_revision).module.check_downgrade(source_revision)


def downgrade():
    check_downgrade(revision)
    op.drop_index("idx_wx_run_retry", table_name="wechat_shipping_run")
    op.drop_column("wechat_shipping_run", "executions")
    op.drop_column("wechat_shipping_run", "retry_at")
