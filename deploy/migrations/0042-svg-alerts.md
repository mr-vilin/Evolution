# 0042 智商检测账号、检测时间与飞书通知

对应 [0042_svg_alerts](../../backend/migrations/versions/0042_svg_alerts.py)。本次修改两张 SVG 表，沿用原有名称唯一约束和系统设置表。第三方上传路径、密钥摘要、收件编号、提示词和 COS 对象不变。

## 升级前

1. 按[发布流程](../ENVIRONMENTS.md)逐环境核验目标、版本和回退点。测试、正式库分别确认授权。低于 0041 时先审核前置迁移，以下检查在 0041 执行。
2. 从目标应用连接执行以下只读检查。核对 MySQL 版本、数据库及会话为 utf8mb4 / utf8mb4_general_ci、时区为 UTC，版本为 0041_svg_inspections。两表应为 InnoDB，结构和唯一索引与 0041 相符，未出现本次新增字段或同名索引，设置键尚未占用。

```sql
SELECT DATABASE(), VERSION(), @@character_set_database, @@collation_database,
       @@character_set_connection, @@collation_connection, @@session.time_zone;
SELECT version_num FROM alembic_version;
SHOW CREATE TABLE svg_sender;
SHOW CREATE TABLE svg_inspection;
SELECT COUNT(*) FROM system_setting WHERE setting_key='svg_feishu_group';
SELECT COUNT(*) AS senders FROM svg_sender;
SELECT status, COUNT(*) FROM svg_inspection GROUP BY status;
SELECT COUNT(*) AS ambiguous_names FROM (
  SELECT TRIM(SUBSTRING_INDEX(name,' [',1)) AS candidate
  FROM svg_sender GROUP BY candidate HAVING COUNT(*) > 1
) AS conflicts;
SELECT COUNT(*) AS orphaned FROM svg_inspection i LEFT JOIN svg_sender s ON s.id=i.sender_id
WHERE s.id IS NULL;
```

3. 核对疑似「名称 [账号]」的旧名称确实表示账号。只有名称非空、单对方括号、账号非空且无空白、拆分后不重名时自动拆分。其余保留原名和空账号，升级后用「补录」填写。若语义不符、存在孤儿或结构漂移，先排查再升级。检查材料仅保留汇总，不记录密钥或账号原文。
4. 停止收件及后台写入，保存加密备份、结构快照、行数和原镜像信息。在隔离环境验证能恢复并演练升级，关闭外部消息投递。确认恢复点和迁移授权后，按发布流程使用对应制品执行 Alembic 升级至 `0042_svg_alerts`。

## 验收

- 执行 `python -m app.persistence.schema_check`，复查版本、应用连接、表结构、字段注释、行数及原有索引。确认 svg_sender 新增 account、key_mask，svg_inspection 新增 checked_at、notice_id、notice_config、notice_due、notice_attempts、notice_status 及 idx_svg_notice_due。
- 恢复写入前运行以下汇总。待补录数与演练一致，后三个异常计数均为 0。旧合格、不合格、待复核记录按终态更新时间回填，旧错误和未完成记录不推算检测时间。

```sql
SELECT COUNT(*) AS missing_accounts FROM svg_sender WHERE account IS NULL;
SELECT COUNT(*) AS unexpected_masks FROM svg_sender WHERE key_mask IS NOT NULL;
SELECT COUNT(*) AS invalid_time FROM svg_inspection
WHERE (status IN ('pass','fail','review') AND NOT (checked_at <=> update_time))
   OR (status NOT IN ('pass','fail','review') AND checked_at IS NOT NULL);
SELECT COUNT(*) AS unexpected_notifications FROM svg_inspection
WHERE notice_status IS NOT NULL OR notice_due IS NOT NULL OR notice_id IS NOT NULL
   OR notice_config IS NOT NULL OR notice_attempts <> 0;
```

- 使用匹配镜像核验 `/health/ready`、页面和旧收件。测试环境用合成数据验证旧 Key 首次鉴权补掩码、账号不可改、重名拒绝和异常分支。飞书默认关闭，按[通知说明](../../docs/svg-inspections.md)配置。实际投递验收需指定并获准使用的群。

## 中断与回退

MySQL DDL 会隐式提交。失败时保持停写，保留中断现场并核对版本及已生效的字段、索引和回填情况，禁止盲目重跑或直接改版本号。仅在未产生账号、掩码、检测时间、通知或群配置等新数据时允许在线回退到 0041。出现 `SVG_ALERT_HISTORY_IN_USE` 时不得绕过保护。若已发生拆分、回填或新写入，先封存新增数据，优先修复后继续升级。确需还原时按已演练的备份方案恢复并核对增量，再回退相匹配的制品，验证结构、收件、密钥和就绪状态后恢复流量。
