"""修复微信小程序表及计数字段的中文备注。"""

from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa


revision = "0040_wechat_comment_alignment"
down_revision = "0039_wechat_shipping_retry"
branch_labels = None
depends_on = None


TABLE_COMMENTS = {
    "wechat_api_call": (
        "微信小程序管理接口调用审计",
        "微信小程序管理接口调用审计。UUID 是服务端生成的审计事件标识",
    ),
    "wechat_miniprogram": (
        "微信小程序登记",
        "微信小程序登记。AppID 是微信外部稳定标识，作为自然主键保留",
    ),
    "wechat_shipping_attempt": (
        "微信小程序逐单上报回查凭据",
        "微信小程序逐单上报回查凭据。AppID、业务日期和支付单号组成防重自然主键",
    ),
    "wechat_shipping_run": (
        "微信小程序订单上报任务执行记录",
        "微信小程序订单上报任务执行记录。AppID 和业务日期组成计划自然主键",
    ),
}

COLUMN_COMMENTS = {
    ("wechat_api_call", "status_code"): (
        "",
        "已观察到的最终 HTTP 状态码",
    ),
    ("wechat_shipping_run", "processed"): (
        "",
        "已经开始处理的订单数",
    ),
    ("wechat_shipping_run", "succeeded"): (
        "",
        "已确认上报成功数",
    ),
    ("wechat_shipping_run", "failed"): (
        "",
        "已确认上报失败数",
    ),
    ("wechat_shipping_run", "unconfirmed"): (
        "",
        "上报结果待核实数，含尚在请求中的订单",
    ),
}


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _assert_expected_comments(connection) -> tuple[dict, dict]:
    table_rows = connection.execute(sa.text(
        "SELECT TABLE_NAME, TABLE_COMMENT "
        "FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() "
        "AND TABLE_NAME IN ('wechat_api_call', 'wechat_miniprogram', "
        "'wechat_shipping_attempt', 'wechat_shipping_run')"
    )).mappings()
    actual_tables = {row["TABLE_NAME"]: row["TABLE_COMMENT"] or "" for row in table_rows}
    for table, (old, new) in TABLE_COMMENTS.items():
        if actual_tables.get(table) not in (old, new):
            raise RuntimeError("WECHAT_COMMENT_UNEXPECTED_TABLE: " + table)

    column_rows = connection.execute(sa.text(
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_COMMENT, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA "
        "FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() "
        "AND ((TABLE_NAME = 'wechat_api_call' AND COLUMN_NAME = 'status_code') "
        "OR (TABLE_NAME = 'wechat_shipping_run' AND COLUMN_NAME IN "
        "('processed', 'succeeded', 'failed', 'unconfirmed')))"
    )).mappings()
    actual_columns = {}
    for row in column_rows:
        key = (row["TABLE_NAME"], row["COLUMN_NAME"])
        expected = ("YES", None) if key[1] == "status_code" else ("NO", "0")
        if (row["COLUMN_TYPE"].lower() != "int unsigned" or row["EXTRA"]
                or (row["IS_NULLABLE"], row["COLUMN_DEFAULT"]) != expected):
            raise RuntimeError("WECHAT_COMMENT_UNEXPECTED_DEFINITION: " + ".".join(key))
        actual_columns[key] = row["COLUMN_COMMENT"] or ""
    for key, (old, new) in COLUMN_COMMENTS.items():
        if actual_columns.get(key) not in (old, new):
            raise RuntimeError("WECHAT_COMMENT_UNEXPECTED_COLUMN: " + ".".join(key))

    return actual_tables, actual_columns


def _set_comments(comments: dict, columns: dict) -> None:
    for table, comment in comments.items():
        op.execute(sa.text(
            f"ALTER TABLE `{table}` COMMENT = {_quote(comment)}"
        ))
    for (table, column), comment in columns.items():
        if (table, column) == ("wechat_api_call", "status_code"):
            definition = "INT UNSIGNED NULL"
        else:
            definition = "INT UNSIGNED NOT NULL DEFAULT 0"
        op.execute(sa.text(
            f"ALTER TABLE `{table}` MODIFY COLUMN `{column}` {definition} "
            f"COMMENT {_quote(comment)}"
        ))


def upgrade() -> None:
    if context.is_offline_mode():
        _set_comments(
            {table: comments[1] for table, comments in TABLE_COMMENTS.items()},
            {column: comments[1] for column, comments in COLUMN_COMMENTS.items()},
        )
        return
    connection = op.get_bind()
    tables, columns = _assert_expected_comments(connection)
    _set_comments(
        {table: comments[1] for table, comments in TABLE_COMMENTS.items() if tables[table] != comments[1]},
        {column: comments[1] for column, comments in COLUMN_COMMENTS.items() if columns[column] != comments[1]},
    )


def downgrade() -> None:
    # 备注对齐不删除业务对象。降级版本时保留已对齐的备注，避免新建库
    # 回到 0039 后又产生与 ORM 不一致的元数据。
    if context.is_offline_mode():
        return
    connection = op.get_bind()
    revision_target = context.get_revision_argument()
    if revision_target != down_revision:
        scripts = ScriptDirectory.from_config(context.config)
        scripts.get_revision(down_revision).module.check_downgrade(revision)
    _assert_expected_comments(connection)
