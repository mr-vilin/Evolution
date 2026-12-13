"""修正微信小程序表的类型、生命周期字段和查询索引。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import INTEGER, TINYINT

revision = "0036_wechat_db_conventions"
down_revision = "0035_wechat_miniprogram"
branch_labels = None
depends_on = None

TABLE_COMMENTS = {
    "wechat_miniprogram": ("微信小程序登记", "微信小程序登记。AppID 是微信外部稳定标识，作为自然主键保留"),
    "wechat_shipping_run": ("微信小程序订单上报任务执行记录", "微信小程序订单上报任务执行记录。AppID 和业务日期组成计划自然主键"),
    "wechat_shipping_attempt": ("微信小程序逐单上报回查凭据", "微信小程序逐单上报回查凭据。AppID、业务日期和支付单号组成防重自然主键"),
    "wechat_api_call": ("微信小程序管理接口调用审计", "微信小程序管理接口调用审计。UUID 是服务端生成的审计事件标识"),
}
COUNT_COMMENTS = {
    "processed": "已经开始处理的订单数",
    "succeeded": "已确认上报成功数",
    "failed": "已确认上报失败数",
    "unconfirmed": "上报结果待核实数，含尚在请求中的订单",
}
HTTP_STATUS_COMMENT = "已观察到的最终 HTTP 状态码"
SHIPPING_TIME_COMMENT = "北京时间每日上报时刻，空表示暂停自动上报"


def _check_existing_values(connection):
    negative = connection.execute(sa.text(
        "SELECT appid FROM wechat_shipping_run "
        "WHERE processed < 0 OR succeeded < 0 OR failed < 0 OR unconfirmed < 0 LIMIT 1"
    )).first()
    if negative:
        raise RuntimeError("WECHAT_NEGATIVE_SHIPPING_COUNT")
    negative_status = connection.execute(sa.text(
        "SELECT id FROM wechat_api_call WHERE status_code < 0 LIMIT 1"
    )).first()
    if negative_status:
        raise RuntimeError("WECHAT_NEGATIVE_HTTP_STATUS")
    invalid_clock = connection.execute(sa.text(
        "SELECT appid FROM wechat_miniprogram WHERE shipping_time IS NOT NULL "
        "AND shipping_time NOT REGEXP '^(0[0-9]|1[0-9]|2[0-3]):[0-5][0-9]$' LIMIT 1"
    )).first()
    if invalid_clock:
        raise RuntimeError("WECHAT_INVALID_SHIPPING_TIME")


def _add_lifecycle(table, create_comment, update_comment):
    op.add_column(table, sa.Column(
        "create_time", sa.DateTime(), nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"), comment=create_comment,
    ))
    op.add_column(table, sa.Column(
        "update_time", sa.DateTime(), nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment=update_comment,
    ))


def _drop_lifecycle(table):
    op.drop_column(table, "update_time")
    op.drop_column(table, "create_time")


def upgrade():
    if not context.is_offline_mode():
        _check_existing_values(op.get_bind())

    op.alter_column(
        "wechat_miniprogram", "orders_enabled",
        new_column_name="is_orders_enabled",
        existing_type=sa.Boolean(),
        type_=sa.Boolean().with_variant(TINYINT(unsigned=True), "mysql"),
        existing_nullable=False,
        nullable=False,
        server_default=sa.text("0"),
        existing_comment="是否查询待发货订单",
        comment="是否查询待发货订单",
    )
    op.alter_column(
        "wechat_miniprogram", "shipping_time",
        existing_type=sa.String(5), type_=sa.Time(), existing_nullable=True,
        existing_comment=SHIPPING_TIME_COMMENT,
    )

    count_type = sa.Integer().with_variant(INTEGER(unsigned=True), "mysql")
    for column, comment in COUNT_COMMENTS.items():
        op.alter_column(
            "wechat_shipping_run", column,
            existing_type=sa.Integer(), type_=count_type,
            existing_nullable=False, nullable=False,
            server_default=sa.text("0"),
            existing_comment=comment,
        )
    op.alter_column(
        "wechat_api_call", "status_code",
        existing_type=sa.Integer(),
        type_=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
        existing_nullable=True, nullable=True,
        existing_comment=HTTP_STATUS_COMMENT,
    )

    _add_lifecycle(
        "wechat_miniprogram",
        "小程序登记记录创建 UTC 时间",
        "小程序登记记录最后修改 UTC 时间",
    )
    _add_lifecycle(
        "wechat_shipping_run",
        "订单上报任务记录创建 UTC 时间",
        "订单上报任务记录最后修改 UTC 时间",
    )
    _add_lifecycle(
        "wechat_shipping_attempt",
        "订单上报尝试记录创建 UTC 时间",
        "订单上报尝试记录最后修改 UTC 时间",
    )
    _add_lifecycle(
        "wechat_api_call",
        "管理接口审计记录创建 UTC 时间",
        "管理接口审计记录最后修改 UTC 时间",
    )

    op.create_index("idx_wx_app_name", "wechat_miniprogram", ["name", "appid"])
    op.create_index("idx_wx_app_schedule", "wechat_miniprogram", ["is_orders_enabled", "shipping_time", "appid"])
    op.create_index("idx_wx_run_app_start", "wechat_shipping_run", ["appid", "started_at", "business_date"])
    op.create_index("idx_wx_run_app_finish", "wechat_shipping_run", ["appid", "finished_at", "business_date"])
    op.create_index("idx_wx_run_status", "wechat_shipping_run", ["appid", "status", "business_date"])
    op.create_index("idx_wx_attempt_status", "wechat_shipping_attempt", ["appid", "business_date", "status", "transaction_id"])
    op.create_index("idx_wx_api_request", "wechat_api_call", ["request_id"])
    op.create_index("idx_wx_api_app_start", "wechat_api_call", ["appid", "started_at"])
    for table, (_, comment) in TABLE_COMMENTS.items():
        op.create_table_comment(table, comment)


def downgrade():
    scripts = ScriptDirectory.from_config(context.config)
    target = context.get_revision_argument()
    downgrades = scripts.iterate_revisions(revision, target, select_for_downgrade=True)
    if any(step.revision == down_revision for step in downgrades):
        # 0035 的数据保护必须在 0036 的任何 MySQL DDL 之前执行。
        scripts.get_revision(down_revision).module.check_downgrade(revision)
        context.get_context().wechat_removal_checked = True

    for table, index in (
        ("wechat_api_call", "idx_wx_api_app_start"),
        ("wechat_api_call", "idx_wx_api_request"),
        ("wechat_shipping_attempt", "idx_wx_attempt_status"),
        ("wechat_shipping_run", "idx_wx_run_status"),
        ("wechat_shipping_run", "idx_wx_run_app_finish"),
        ("wechat_shipping_run", "idx_wx_run_app_start"),
        ("wechat_miniprogram", "idx_wx_app_schedule"),
        ("wechat_miniprogram", "idx_wx_app_name"),
    ):
        op.drop_index(index, table_name=table)

    # 先保留 TIME 的完整文本表示，再收窄到原来的 HH:MM。
    op.alter_column(
        "wechat_miniprogram", "shipping_time",
        existing_type=sa.Time(), type_=sa.String(8), existing_nullable=True,
        existing_comment=SHIPPING_TIME_COMMENT,
    )
    op.execute(
        "UPDATE wechat_miniprogram SET shipping_time = LEFT(shipping_time, 5) "
        "WHERE shipping_time IS NOT NULL"
    )
    op.alter_column(
        "wechat_miniprogram", "shipping_time",
        existing_type=sa.String(8), type_=sa.String(5), existing_nullable=True,
        existing_comment=SHIPPING_TIME_COMMENT,
    )
    op.alter_column(
        "wechat_miniprogram", "is_orders_enabled",
        new_column_name="orders_enabled",
        existing_type=sa.Boolean().with_variant(TINYINT(unsigned=True), "mysql"),
        type_=sa.Boolean(), existing_nullable=False, nullable=False,
        server_default=None, existing_comment="是否查询待发货订单",
        comment="是否查询待发货订单",
    )
    for column, comment in COUNT_COMMENTS.items():
        op.alter_column(
            "wechat_shipping_run", column,
            existing_type=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
            type_=sa.Integer(), existing_nullable=False, nullable=False,
            server_default=None,
            existing_comment=comment,
        )
    op.alter_column(
        "wechat_api_call", "status_code",
        existing_type=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
        type_=sa.Integer(), existing_nullable=True, nullable=True,
        existing_comment=HTTP_STATUS_COMMENT,
    )

    for table in (
        "wechat_api_call",
        "wechat_shipping_attempt",
        "wechat_shipping_run",
        "wechat_miniprogram",
    ):
        _drop_lifecycle(table)
    for table, (comment, _) in TABLE_COMMENTS.items():
        op.create_table_comment(table, comment)
