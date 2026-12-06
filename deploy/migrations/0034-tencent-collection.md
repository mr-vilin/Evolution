# 0034 腾讯云数据采集

在目标环境备份数据库并验证可恢复，暂停费用 worker 和配置写入，检查版本及运行中任务。运行中的尝试完成后再升级。

```sql
SELECT DATABASE(), VERSION(), @@character_set_connection, @@collation_connection;
SELECT version_num FROM alembic_version;
SELECT frequency, is_enabled, COUNT(*) FROM tencent_sync_config WHERE business='cost' GROUP BY frequency,is_enabled;
SELECT id,account_id,status FROM tencent_sync_job WHERE status IN ('running','retry_wait');
SELECT COUNT(*) FROM tencent_cost_period;
```

升级前版本为 `0033_tencent_credentials`。使用项目迁移入口升级至 `0034_cost_collection`。原开启的日、周、月计划切换为自动采集。其余存量账号关闭。系统保留费用与执行历史，升级后 worker 按新计划入队。新登记账号自动开启。

```sql
SELECT version_num FROM alembic_version;
SELECT is_enabled,reconcile_day,COUNT(*) FROM tencent_sync_config WHERE business='cost' GROUP BY is_enabled,reconcile_day;
SELECT COUNT(*) FROM tencent_account a LEFT JOIN tencent_sync_config c
  ON c.account_id=a.id AND c.business='cost' WHERE c.id IS NULL;
SELECT COUNT(*) FROM tencent_cost_period;
```

核对配置数量、开关分布、费用记录数和默认对账日 3。已有自动整月成功记录可作为核对证据。迁移期间发生错误时保留现场，恢复升级前数据库备份与对应版本应用，再核对原配置和费用记录。已有新任务时回退须保留其执行历史。
