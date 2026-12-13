# 0036 微信小程序数据库规范修正

## 修正内容

- `orders_enabled` 改为 `is_orders_enabled`，使用 MySQL unsigned tinyint，并保留 0／1 布尔语义。
- 发货任务的处理数、成功数、失败数和待核实数改为 unsigned integer，HTTP 状态码改为 unsigned integer。
- `shipping_time` 改为 MySQL `TIME`，应用接口继续使用 `HH:MM` 字符串。
- 四张微信表补充 `create_time` 和 `update_time`，由数据库维护创建和最后修改时间。
- 保留计数与 HTTP 状态字段的中文注释，统一四张表的说明与 ORM 定义。
- 为页面排序、Worker 调度、任务历史、逐单回查和接口审计查询补充 `idx_` 索引。

AppID、微信支付单号和服务端 UUID 保留为外部稳定标识或审计事件标识。它们作为自然主键或事件主键使用，属于项目对通用 INT 自增主键规则的有记录例外。发货尝试表是按任务和支付单号防重的纯关联记录，四张表的生命周期字段仍保留以满足审计和维护需要。凭据密文使用 TEXT 是因为 URL、Bearer Token 和 AppSecret 的输入上限叠加 Fernet 编码后可能超过普通 VARCHAR 的安全长度，字段不参与索引。

## 执行前检查

确认当前版本为 `0035_wechat_miniprogram`。检查发货计数和 HTTP 状态码没有负值，检查已有 `shipping_time` 均为 `HH:MM`，并准备可恢复的数据库备份。迁移会保留已有小程序、任务、逐单尝试和接口审计记录。

## 执行与验证

使用项目 Alembic 入口升级至 `0036_wechat_db_conventions`。核对列名、unsigned 类型、TIME 类型、默认值、生命周期字段、中文备注、索引列序、InnoDB、`utf8mb4_general_ci` 和 `alembic_version`。启动候选应用后核对 `/health/ready`，并验证页面登记、订单设置和任务历史接口的既有响应格式。

## 失败恢复

MySQL DDL 可能部分提交。中途失败时保持应用停写，核对已完成的列变更和索引，再按备份恢复或补齐已审查的 DDL。降级至 `0035_wechat_miniprogram` 会删除本次新增索引和生命周期字段，并恢复旧列名和类型，不会删除微信业务记录。

跨 `0035` 回退时，在执行任何 DDL 前检查微信记录和目标版本涉及的旧迁移保护。此前已应用 `0036` 开发快照的环境需单独核对表及字段注释，必要时通过注释修正脚本对齐，保留现有业务记录和生命周期字段。
