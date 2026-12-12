"""修正微信小程序表的类型、生命周期字段和查询索引。"""
from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import INTEGER, TINYINT

revision = "0036_wechat_db_conventions"
down_revision = "0035_wechat_miniprogram"
branch_labels = None
depends_on = None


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
    op.execute(
        "UPDATE wechat_miniprogram SET shipping_time = CONCAT(shipping_time, CHAR(58), CHAR(48), CHAR(48)) "
        "WHERE shipping_time IS NOT NULL"
    )
    op.alter_column(
        "wechat_miniprogram", "shipping_time",
        existing_type=sa.String(5), type_=sa.Time(), existing_nullable=True,
        comment="北京时间每日上报时刻，空表示暂停自动上报",
    )

    count_type = sa.Integer().with_variant(INTEGER(unsigned=True), "mysql")
    for column in ("processed", "succeeded", "failed", "unconfirmed"):
        op.alter_column(
            "wechat_shipping_run", column,
            existing_type=sa.Integer(), type_=count_type,
            existing_nullable=False, nullable=False,
            server_default=sa.text("0"),
        )
    op.alter_column(
        "wechat_api_call", "status_code",
        existing_type=sa.Integer(),
        type_=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
        existing_nullable=True, nullable=True,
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


def downgrade():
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

    op.execute(
        "UPDATE wechat_miniprogram SET shipping_time = TIME_FORMAT(shipping_time, CONCAT('%H', CHAR(58), '%i')) "
        "WHERE shipping_time IS NOT NULL"
    )
    op.alter_column(
        "wechat_miniprogram", "shipping_time",
        existing_type=sa.Time(), type_=sa.String(5), existing_nullable=True,
        comment="北京时间每日上报时刻，空表示暂停自动上报",
    )
    op.alter_column(
        "wechat_miniprogram", "is_orders_enabled",
        new_column_name="orders_enabled",
        existing_type=sa.Boolean().with_variant(TINYINT(unsigned=True), "mysql"),
        type_=sa.Boolean(), existing_nullable=False, nullable=False,
        server_default=None, existing_comment="是否查询待发货订单",
        comment="是否查询待发货订单",
    )
    for column in ("processed", "succeeded", "failed", "unconfirmed"):
        op.alter_column(
            "wechat_shipping_run", column,
            existing_type=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
            type_=sa.Integer(), existing_nullable=False, nullable=False,
            server_default=None,
        )
    op.alter_column(
        "wechat_api_call", "status_code",
        existing_type=sa.Integer().with_variant(INTEGER(unsigned=True), "mysql"),
        type_=sa.Integer(), existing_nullable=True, nullable=True,
    )

    for table in (
        "wechat_api_call",
        "wechat_shipping_attempt",
        "wechat_shipping_run",
        "wechat_miniprogram",
    ):
        _drop_lifecycle(table)
