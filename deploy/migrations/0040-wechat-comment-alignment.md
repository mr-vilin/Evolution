# 0040 微信表备注对齐

## 范围

本迁移只修复 4 张微信表和 1 个 HTTP 状态码和 4 个任务计数字段的中文 `COMMENT` 元数据。它不修改业务数据、字段类型、空值约束、默认值、索引或排序规则。

## 执行前检查

1. 核对 `SELECT version_num FROM alembic_version` 为 `0039_wechat_shipping_retry`。
2. 核对 4 张表为 InnoDB，数据库和连接为 `utf8mb4` / `utf8mb4_general_ci`。
3. 保存 `SHOW CREATE TABLE`、字段元数据和相关表行数。迁移不需要停同步以外的业务读取，但按标准发布流程执行。

先停写并保存加密备份，完成隔离恢复和升级演练后执行迁移。已对齐项跳过 ALTER，遇到未知字段类型、默认值或可空约束时中止。迁移只接受旧备注或目标备注。发现其他备注内容时停止，避免覆盖未登记的人工修改。

## 执行后验收

1. 运行 `python -m app.persistence.schema_check`，应不再出现 `wechat_api_call.comment`、`wechat_api_call.status_code.comment`、`wechat_miniprogram.comment`、`wechat_shipping_attempt.comment`、`wechat_shipping_run.comment`、`wechat_shipping_run.failed.comment`、`wechat_shipping_run.processed.comment`、`wechat_shipping_run.succeeded.comment` 和 `wechat_shipping_run.unconfirmed.comment`。
2. 对照迁移前后字段类型、默认值、索引、表行数和业务数据摘要。
3. 通过标准发布流程验证应用、MCP、HTTPS 和静态资源。

## 回退

`downgrade 0039_wechat_shipping_retry` 保留已经对齐的备注，不删除表、不删除字段、不改变业务数据。这样新建库和历史库在回退版本后都继续符合当前 ORM 备注定义。失败时保留现场，按迁移前结构快照核对后再重试。
