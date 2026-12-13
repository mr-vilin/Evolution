"""微信小程序登记和订单上报记录。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = "0035_wechat_miniprogram"
down_revision = "0034_cost_collection"
branch_labels = None
depends_on = None

TABLE_OPTIONS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_general_ci"}


def upgrade():
    op.create_table(
        "wechat_miniprogram",
        sa.Column("appid", sa.String(32), primary_key=True, comment="微信小程序 AppID"),
        sa.Column("name", sa.String(120), nullable=False, comment="管理页面显示的小程序名称"),
        sa.Column("token_mode", sa.String(12), nullable=False, comment="凭据获取方式 url 或 secret"),
        sa.Column("credential_ciphertext", sa.Text, nullable=False, comment="加密后的凭据来源配置"),
        sa.Column("orders_enabled", sa.Boolean, nullable=False, comment="是否查询待发货订单"),
        sa.Column("shipping_time", sa.String(5), comment="北京时间每日上报时刻，空表示暂停自动上报"),
        sa.Column("item_description", sa.String(120), comment="自动上报使用的商品描述"),
        sa.Column("schedule_updated_at", sa.DateTime, nullable=False, comment="当前上报计划开始生效的 UTC 时间"),
        comment="微信小程序登记",
        **TABLE_OPTIONS,
    )
    op.create_table(
        "wechat_shipping_run",
        sa.Column("appid", sa.String(32), primary_key=True, comment="执行任务的小程序 AppID"),
        sa.Column("business_date", sa.Date, primary_key=True, comment="计划所属北京时间日期"),
        sa.Column("started_at", sa.DateTime, nullable=False, comment="任务开始的 UTC 时间"),
        sa.Column("finished_at", sa.DateTime, comment="任务结束的 UTC 时间"),
        sa.Column("status", sa.String(24), nullable=False, comment="执行状态 running、succeeded、partial、failed 或 interrupted"),
        sa.Column("inputs", sa.JSON, nullable=False, comment="本次任务实际使用的无凭据配置"),
        sa.Column("processed", sa.Integer, nullable=False, comment="已经开始处理的订单数"),
        sa.Column("succeeded", sa.Integer, nullable=False, comment="已确认上报成功数"),
        sa.Column("failed", sa.Integer, nullable=False, comment="已确认上报失败数"),
        sa.Column("unconfirmed", sa.Integer, nullable=False, comment="上报结果待核实数，含尚在请求中的订单"),
        sa.Column("error_code", sa.String(64), comment="任务级失败或中断代码"),
        comment="微信小程序订单上报任务执行记录",
        **TABLE_OPTIONS,
    )
    op.create_table(
        "wechat_shipping_attempt",
        sa.Column("appid", sa.String(32), primary_key=True, comment="关联任务的小程序 AppID"),
        sa.Column("business_date", sa.Date, primary_key=True, comment="关联任务的北京时间日期"),
        sa.Column("transaction_id", sa.String(64), primary_key=True, comment="用于防重和回查的微信支付单号"),
        sa.Column("status", sa.String(16), nullable=False, comment="订单上报结果 succeeded、failed 或 unconfirmed"),
        comment="微信小程序逐单上报回查凭据",
        **TABLE_OPTIONS,
    )
    op.create_table(
        "wechat_api_call",
        sa.Column("id", sa.String(36), primary_key=True, comment="微信小程序管理接口调用审计事件标识"),
        sa.Column("request_id", sa.String(36), nullable=False, comment="本次管理请求关联标识"),
        sa.Column("appid", sa.String(32), comment="调用涉及的小程序 AppID"),
        sa.Column("actor_id", sa.String(191), comment="已认证管理员开放标识"),
        sa.Column("action", sa.String(64), nullable=False, comment="登记的管理接口动作"),
        sa.Column("method", sa.String(16), nullable=False, comment="实际 HTTP 方法"),
        sa.Column("route", sa.String(255), nullable=False, comment="接口路由模板"),
        sa.Column("status_code", sa.Integer, comment="已观察到的最终 HTTP 状态码"),
        sa.Column("outcome", sa.String(24), nullable=False, comment="调用结果 responded、failed 或 aborted"),
        sa.Column("started_at", sa.DateTime, nullable=False, comment="请求开始 UTC 时间"),
        sa.Column("finished_at", sa.DateTime, nullable=False, comment="请求结束 UTC 时间"),
        comment="微信小程序管理接口调用审计",
        **TABLE_OPTIONS,
    )


def check_downgrade(source_revision):
    if context.is_offline_mode():
        raise RuntimeError("WECHAT_MINIPROGRAM_DOWNGRADE_REQUIRES_DATA_CHECK")
    if op.get_bind().scalar(sa.text(
        "SELECT 1 FROM wechat_miniprogram LIMIT 1"
    )) or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM wechat_shipping_run LIMIT 1"
    )) or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM wechat_shipping_attempt LIMIT 1"
    )) or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM wechat_api_call LIMIT 1"
    )):
        raise RuntimeError("WECHAT_MINIPROGRAM_DOWNGRADE_EVIDENCE")
    # MySQL DDL 会隐式提交，跨版本回退先执行旧迁移的只读保护。
    scripts = ScriptDirectory.from_config(context.config)
    original_target = context.get_revision_argument()
    downgrades = list(scripts.iterate_revisions(source_revision, original_target, select_for_downgrade=True))
    target = downgrades[-1].down_revision
    if target != down_revision:
        bind = op.get_bind()
        relative = original_target.startswith("-") if isinstance(original_target, str) else False
        relative_count = int(original_target[1:]) if relative and original_target[1:].isdigit() else 0
        revision_target = scripts.get_revision(target).revision if target else ""
        if (relative and relative_count >= 5) or revision_target < "0020_tencent_history":
            scripts.get_revision("0020_tencent_history").module.check_downgrade(original_target)
        if bind.scalar(sa.text("SELECT 1 FROM tencent_account WHERE credential_ciphertext IS NOT NULL LIMIT 1")):
            raise RuntimeError("TENCENT_CREDENTIAL_DOWNGRADE_EVIDENCE")
        if bind.scalar(sa.text(
            "SELECT 1 FROM tencent_sync_job WHERE predecessor_id IS NOT NULL "
            "OR JSON_UNQUOTE(JSON_EXTRACT(snapshot,'$.task_type')) IN ('manual','monthly','daily') LIMIT 1"
        )):
            raise RuntimeError("TENCENT_COLLECTION_DOWNGRADE_EVIDENCE: 请从升级前备份恢复")
        if bind.scalar(sa.text(
            "SELECT 1 FROM tencent_sync_config c WHERE frequency='collection' AND revision>0 "
            "AND NOT EXISTS (SELECT 1 FROM change_log l WHERE l.source='collection_migration' "
            "AND l.object_id=CAST(c.id AS CHAR) AND c.revision=JSON_EXTRACT(l.before_data,'$.revision')) LIMIT 1"
        )):
            raise RuntimeError("TENCENT_COLLECTION_DOWNGRADE_EVIDENCE: 请从升级前备份恢复配置")


def downgrade():
    if not getattr(context.get_context(), "wechat_removal_checked", False):
        check_downgrade(revision)
    op.drop_table("wechat_api_call")
    op.drop_table("wechat_shipping_attempt")
    op.drop_table("wechat_shipping_run")
    op.drop_table("wechat_miniprogram")
