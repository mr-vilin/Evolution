# 0029 组织架构资料与租户令牌

适用 MySQL 8.4。发布前用部署目标的应用连接核对以下结果，并按环境发布流程备份数据库、记录备份号和旧镜像。迁移前版本应为 `0028_sync_result_queries`，连接、库和 department 表使用 utf8mb4_general_ci。新字段和新表应不存在。

```sql
SELECT DATABASE(), VERSION(), @@character_set_connection, @@collation_connection;
SELECT version_num FROM alembic_version;
SHOW CREATE TABLE department;
SHOW TABLES LIKE 'feishu_tenant_token';
```

执行授权后，在对应环境运行项目 Alembic 升级流程。新字段允许 NULL，升级后旧记录显示“待同步”。同步收到明确空列表或空群 ID 时才显示“未设置”。令牌按环境、应用、租户分开，利用数据库行锁协调获取，缓存保存密文，不需要新增外部服务或配置。

升级后核对迁移版本 `0029_department_details`、两列及缓存表的类型、可空性、中文注释和表排序规则。用只读管理员打开已有部门，核对本地资料可见。已有群绑定时群名称和群主单独刷新。复核时只查缓存元数据。

```sql
SELECT version_num FROM alembic_version;
SHOW FULL COLUMNS FROM department WHERE Field IN ('leaders','chat_id');
SHOW CREATE TABLE feishu_tenant_token;
```

MySQL DDL 可能部分提交。中断后记录实际版本与已创建对象，停止后续发布，按备份恢复登记的版本及结构，核对后再重试。回退至 0028 前备份新增负责人和群绑定，协调停止使用新结构的调用方，再按发布流程回退数据库和应用。降级会移除新增列及缓存，后续升级需重新同步或从备份恢复部门资料，令牌会重新获取。

## 性能验收

以同一管理员、部门、浏览器、网络和数据量各做一次冷启动与重复打开。在浏览器性能面板或 `performance.getEntriesByType('measure')` 查看 `organization.tree`、`organization.summary`、`organization.people`、`organization.department` 和 `organization.chat` 的 `request`、`render` 毫秒数。前者包含请求及响应解析，后者到 React 布局提交。每阶段保留最近一次成功的测量，切换部门前记录首屏结果。旧版本可用网络面板与 Performance 录制对应首屏和抽屉。生产对比需记录部署版本、采样时间和实测数据。
