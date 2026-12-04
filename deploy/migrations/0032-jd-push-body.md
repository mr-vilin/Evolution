# 京东推送原文迁移 0032

正式执行前核对目标实例、库名、连接排序规则、当前版本 `0031_jd_tokens`、既有两张京东表和新表名空闲。先备份并在隔离库演练恢复。获准后执行 `alembic upgrade 0032_jd_push_body`。该迁移仅新增表，旧推送没有原文可回填。

执行后核对 `SHOW CREATE TABLE jd_push_body`、版本号和应用就绪状态。预期为 InnoDB、utf8mb4_general_ci，request_id 为主键，raw_body 为 MEDIUMBLOB。用已知请求编号查询 `SELECT CONVERT(raw_body USING utf8mb4) FROM jd_push_body WHERE request_id = :request_id`。表单保留原有百分号编码。

若 DDL 后版本号未更新，先检查新表定义和行数，保留新写入，再根据备份恢复到一致状态。需要回退时先暂停京东回调写入，备份并验证原文可恢复，然后按授权流程回退应用及执行 `alembic downgrade 0031_jd_tokens`。降级会删除原文表。
