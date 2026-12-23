# 0039 微信发货重试

## 迁移前

1. 仅在已授权的目标环境执行。核对 `SELECT DATABASE(), VERSION(), @@character_set_connection, @@collation_connection, @@session.time_zone`，开发测试基线为 MySQL 8.4、utf8mb4、utf8mb4_general_ci、+00:00。逐环境核对实际结构和版本。
2. 确认 `SELECT version_num FROM alembic_version` 为 `0038_wechat_notifications`。检查 `SHOW CREATE TABLE wechat_shipping_run` 及 `wechat_shipping_attempt` 的 InnoDB 引擎、排序规则、字段和索引。核对无运行中发货任务后，在维护窗口暂停应用和 worker，保存旧镜像、配置及加密备份，在隔离库验证恢复。
3. 记录任务和逐单表的行数与状态统计。执行 `alembic upgrade 0039_wechat_shipping_retry`。新列 `retry_at`、`executions` 和索引 `idx_wx_run_retry(retry_at, appid)` 只涉及任务表，升级不会补发历史订单。

## 迁移后

启动 worker 前复核版本，运行 `python -m app.persistence.schema_check` 并对照升级前的结构和数量。检查两列允许空值、类型为 DATETIME 和 JSON，带中文注释，现有记录的两列都应为空。保存验证结果，再按标准发布流程切换应用并检查就绪状态。

在隔离环境模拟获取列表失败，检查下一轮间隔 15 分钟、最多重试 3 次，跨日停止。模拟超时和重复点击，确认订单处理总数不重复累计，结果不明的订单只回查。真实补发需要单独核对目标并确认，不能用真实订单试跑。

## 恢复

MySQL DDL 可能部分提交。失败时停止切换，保留现场并比对结构，使用已演练的备份和匹配的原镜像恢复。只有两列均未使用且在授权窗口内，才允许 `alembic downgrade 0038_wechat_notifications`。已排队或已有执行历史时降级会拒绝，禁止清空字段绕过保护。已有新业务数据时先核对增量与微信侧状态，再制定恢复方案，避免重放已发货订单。
