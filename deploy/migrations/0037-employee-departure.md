# 0037 员工离职前任职快照

## 范围

从 `0036_wechat_db_conventions` 升至 `0037_employee_departure`，只新建 `employee_departure_snapshot`。迁移本身不回填。员工标识和发布标识联合唯一，按员工标识和自增主键取最近记录。历史引用不加外键，部门改名和人员复职均保留原记录。

同步在已有发布事务中、修改部门与成员前保存有效转失效的任职信息。飞书删除或退出可能先于离职标记，因此只有当前明确离职的员工才在管理员组织列表和详情中显示记录。重复失效不会覆盖记录。时间是系统检测时间。快照不参与部门、门店、权限、统计或公开接口计算。

## 执行前

按 [环境与发布流程](../ENVIRONMENTS.md) 核对目标、迁移授权、备份和恢复演练，分别核对测试库和正式库。使用应用连接检查以下结果，确认旧版、UTC、utf8mb4、utf8mb4_general_ci、无同名表，employee.id 为 varchar(191)，change_log.publication_id 为 varchar(32)。保存结构快照和人员、关系及版本的基线。已有同名表或版本不符时停止，检查是否曾部分执行。

```sql
SELECT VERSION(), DATABASE(), @@character_set_connection, @@collation_connection, @@time_zone;
SELECT version_num FROM alembic_version;
SELECT TABLE_NAME, ENGINE, TABLE_COLLATION FROM information_schema.TABLES
 WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN
 ('employee','department','employee_department','change_log','employee_departure_snapshot');
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLLATION_NAME FROM information_schema.COLUMNS
 WHERE TABLE_SCHEMA = DATABASE() AND ((TABLE_NAME='employee' AND COLUMN_NAME='id')
 OR (TABLE_NAME='change_log' AND COLUMN_NAME='publication_id'));
SELECT data_version, initialization_status FROM org_dataset_state WHERE id=1;
SELECT COUNT(*), SUM(is_resigned=1) FROM employee;
SELECT COUNT(*), SUM(is_active=1) FROM employee_department;
```

## 升级和独立回填

1. 使用候选构建的后端入口运行 `python -m app.directory.backfill_departures`。默认只读，支持旧库。核对数据版本、离职总人数、已有快照人数、可新增人数、可恢复主部门、职务及两者兼有人数。只读取明确离职且没有快照的员工，取最后一次有效转失效前的字段，同一发布的关系变更及当时的部门路径。首次采集时已离职且缺乏证据的人员跳过。职务明确清空时不沿用旧值。
2. 经授权在维护窗口停写，用项目 Alembic 入口执行 `upgrade 0037_employee_departure`。核对 `SHOW CREATE TABLE employee_departure_snapshot`、版本、InnoDB、排序规则、索引、中文备注和 `python -m app.persistence.schema_check`。旧应用不支持新迁移头。
3. 重新只读预览。经回填授权后运行 `python -m app.directory.backfill_departures --apply --expected-version <本次预览的data_version>`。锁定数据集，在同一事务中每 100 行刷新，成功写入后版本递增一次。版本变化需重新预览。数据规模大幅增长时先核对日志扫描量、内存、锁等待和复制延迟。
4. 再次预览应无新增候选，已有记录数与新增量一致。核对下列统计和迁移前基线。按发布流程验证新构建的 `/health/ready`、已离职列表与详情、在职人数、门店和权限。缺失信息显示短横。

```sql
SELECT source, COUNT(*), COUNT(primary_department_id), COUNT(job_title)
  FROM employee_departure_snapshot GROUP BY source;
SELECT COUNT(*) FROM employee_departure_snapshot s
  LEFT JOIN employee e ON e.id=s.employee_id WHERE e.id IS NULL;
```

## 失败恢复

回填异常时事务回滚。提交结果不确定时先重新预览，核对版本和统计。MySQL DDL 可能部分提交，结构不全时保持停写，核对建表、索引及版本记录。只有新表为空且已保存备份时，才可经授权在线降级至 `0036_wechat_db_conventions`。有快照时降级会拒绝删表，需保存新增记录，在隔离库验证备份恢复和增量数据保全方案后再切回匹配的数据库与应用版本。不得直接删表或手工改版本号。
