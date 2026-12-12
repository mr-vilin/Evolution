# 0035 微信小程序

## 执行前

确认目标是已登记的 MySQL 实例，核对实际版本、库名、库及会话排序规则。迁移基准为 `0034_cost_collection`。确认 `wechat_miniprogram`、`wechat_shipping_run`、`wechat_shipping_attempt`、`wechat_api_call` 四张表尚不存在，并准备可恢复的数据库备份。在隔离 MySQL 8.4 库先演练升级。

## 执行与验证

使用项目 Alembic 入口升级至 `0035_wechat_miniprogram`。检查 `alembic_version` 与四张新表的字段、中文备注、InnoDB、`utf8mb4_general_ci` 和主键。关联完整性由应用层校验。已有业务表结构及数据应保持一致。启动候选应用后核对 `/health/ready`。

登记前配置 `WECHAT_CREDENTIAL_ENCRYPTION_KEY`。可运行 `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成 Fernet 密钥。将密钥保存在目标环境的服务端配置中，并在重启和部署期间保持一致。URL 取令牌模式要求后端可访问公网 HTTPS 地址。密钥模式使用微信稳定版普通模式。

## 失败恢复

MySQL DDL 可能部分提交。中途失败时先核对已创建表、现有数据和迁移版本，再按经演练的备份恢复或补齐已审查的建表语句。空模块可停写后在线降级至 `0034_cost_collection`。已有登记或执行数据时在线降级会拒绝删表，需先按数据库迁移流程保存数据并确认恢复方案。离线降级也会拒绝生成删除语句。

后续 `0036_wechat_db_conventions` 对本迁移新增的四张表补充规范化类型、生命周期字段和查询索引。已经执行过 `0035` 的环境应继续升级 `0036`，不要重跑或修改已应用的 `0035`。
