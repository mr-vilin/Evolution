# 同步任务结果查询迁移

迁移从 `0027_org_change_context` 升至 `0028_sync_result_queries`。为 `org_sync_job` 增加结果发布版本，默认值为 `0`，为 `change_log` 增加按任务 ID、提交时间和日志 ID 排列的索引。

## 执行前

核实目标为 MySQL 8.4、InnoDB，连接字符集与排序规则为 `utf8mb4` / `utf8mb4_general_ci`。用 `SELECT version_num FROM alembic_version` 核对版本，用 `SHOW FULL COLUMNS FROM org_sync_job` 和 `SHOW INDEX FROM change_log` 检查新增对象是否已经存在，并记录两表的行数。评估索引构建的磁盘空间和元数据锁等待时间，在隔离库演练并按部署流程准备回退点。

## 执行后

核对 Alembic 版本、字段默认值和中文备注，确认索引列顺序及原行数。用代表性的任务 ID 执行 `EXPLAIN SELECT id, before_data, after_data FROM change_log WHERE job_id = ? ORDER BY committed_at, id`，分别看变更多、变更少和无变更的任务。以当前应用构建通过数据库就绪检查，并验证表格随批次提交刷新。

## 失败恢复

MySQL DDL 可能部分提交。先复核字段、索引和 Alembic 版本，再按实际状态恢复至迁移前的检查点或按已审查的 DDL 补齐。已完整执行的迁移可在应用进程停写后，由候选制品执行 `alembic downgrade 0027_org_change_context`，删除新增索引和发布版本字段，再核对目标结构与原行数。
