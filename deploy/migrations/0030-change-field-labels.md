# 0030 组织变更字段名称

升级前核对目标 MySQL 8.4、数据库名、会话字符集及排序规则和 Alembic 当前版本 `0029_department_details`。备份系统设置和迁移版本。执行标准 Alembic 升级流程。

升级后核对版本 `0030_change_field_labels`。在 `system_setting` 检查 `change_field_labels.employee` 和 `change_field_labels.department` 两条设置。新建配置中，同一个 `leader_user_id` 应分别显示“直属上级”和“主负责人”，部门 `leaders` 显示“负责人名单”。原有配置组（含空组）应与备份一致。

如需回退，按发布流程回到 0029 及对应应用镜像。降级保留这两条配置，旧应用忽略它们，再升级继续沿用管理员修改。此次迁移只涉及标签，不需要重跑同步。
