# 0043 员工席位

[迁移脚本](../../backend/migrations/versions/0043_employee_seats.py)只增加可空的 `employee.seat_names` JSON 列，默认 SQL NULL。员工表已有超过 30 列，席位属于员工资料，随单人详情整体刷新，读取沿用员工主键，不分拆查询、不增加筛选索引或外键。多席位按名称数组保存，未分配为 `[]`。旧数据不回填猜测值。

## 执行前

按[环境与发布流程](../ENVIRONMENTS.md)逐环境确认目标、授权和回退点。停写并等同步任务结束，保存加密备份、原镜像、结构快照和员工数。在隔离库完成恢复及迁移演练。通过目标应用连接核对下列结果，基线应为 `0042_svg_alerts`，员工表应使用 InnoDB，库、表及连接应使用 utf8mb4 和 utf8mb4_general_ci，会话时区应为 +00:00。表中应没有同名列。更早的版本先逐项核对前置迁移。

```sql
SELECT DATABASE(), VERSION(), @@character_set_database, @@collation_database,
       @@character_set_connection, @@collation_connection, @@session.time_zone;
SELECT version_num FROM alembic_version;
SHOW CREATE TABLE employee;
SELECT COUNT(*) FROM employee;
```

## 升级与验证

按授权流程使用对应版本的制品执行 Alembic 升级至 `0043_employee_seats`。重复上述查询，核对行数不变、仅增加席位列且中文注释与脚本一致。检查 `app.persistence.schema_check` 无错误、`/health/ready` 正常。首次同步前下列查询应只有未采集组。

```sql
SELECT JSON_TYPE(seat_names) AS seat_type,
       JSON_UNQUOTE(JSON_EXTRACT(field_readability, '$.seat_names')) AS readability,
       COUNT(*) AS members
FROM employee GROUP BY seat_type, readability;
```

确认应用有 `contact:user.assign_info:read`，按授权执行一次全量同步。对照[接口约定](../../docs/backend-api.md#成员席位)，抽查已分配、未分配和字段缺省人员的详情。

## 失败恢复

停止写入，核对实际列和版本。MySQL DDL 会隐式提交，列存在而版本未推进时禁止直接重跑。尚无任何席位数据且版本一致时，经授权可在线降至 0042，核对原结构和行数后恢复旧镜像。已有席位数据时降级脚本拒绝删列。保留故障现场和增量，优先向前修复，确需恢复时先在隔离库还原备份、核对并处理新增业务数据，再按回退流程切换。
