# 0038 微信小程序通知

## 升级与恢复

1. 分别在目标环境确认 `SELECT DATABASE(), VERSION(), @@character_set_connection, @@collation_connection, @@session.time_zone`。按项目 MySQL 8.4 基线检查连接为 utf8mb4、utf8mb4_general_ci、+00:00。核对 `alembic_version` 为 `0037_employee_departure`，核对 `SHOW CREATE TABLE wechat_miniprogram`、`wechat_shipping_run`、`system_setting` 的实际定义、InnoDB 和排序规则。
2. 在获准的维护窗口暂停应用与 worker，备份数据库、现用镜像及配置。在独立恢复库验证可恢复后执行 `alembic upgrade 0038_wechat_notifications`。只增加两个组件阈值、当前提醒状态、下次检查时间、发货任务的下次通知时间和相应索引。存量阈值及投递时间均为空。
3. 核对版本并运行 `python -m app.persistence.schema_check`，检查两表新增字段的类型、空值、中文备注，以及 `idx_wx_run_notify(notify_at, appid)`。核对发货历史数量与升级前一致。替换应用镜像后检查 `/health/ready`。
4. MySQL DDL 可部分提交。升级失败时保留现场并核对实际结构，使用已验证的备份恢复匹配旧镜像的数据库。未使用通知配置时可在维护窗口执行 `alembic downgrade 0037_employee_departure`。已有 Webhook、阈值或待发送汇总时，降级会停止以保护数据。

## 配置与验收

- 在「微信小程序 → 组件用量 → 通知总配置」保存公网 HTTPS Webhook。应用和微信 worker 使用同一现有 `WECHAT_CREDENTIAL_ENCRYPTION_KEY`。地址加密存储，重新打开仅显示已配置。飞书接收 `msg_type: text`，企业微信和钉钉官方机器人接收 `msgtype: text`。自建接收端使用飞书文本格式，返回 HTTP 2xx 表示接受。清除地址会同时清除签名密钥并停止推送。
- 在飞书或钉钉机器人安全设置中启用签名，复制对应密钥。在「通知总配置」勾选「签名校验」，填写签名密钥并保存。再次打开时应保持勾选，地址和密钥均不回显。更换地址时重新输入密钥。企业微信使用地址中的 `key`，自建接收端按飞书协议验签。用测试机器人核对余量提醒和发货汇总是否通过验签，核对失败回执对应的事件 ID。
- 在小程序「设置 → 余量通知」单独勾选组件，输入正整数并保存。每日通知时间默认北京时间 10:00，可按小程序修改。重新打开设置核对时间与阈值。设置时间已过时从次日开始。在测试小程序将阈值设为高于当前余量的值，等待后台检查并核对名称、组件、实际余量与阈值。等于阈值时无消息。每个组件每天最多提醒一次，次日仍低于阈值时再次提醒。
- 在「订单设置」启用自动上报发货。在经授权发货的测试小程序核对任务终态、北京时间业务日期及群内汇总，成功、失败、待核实和处理总数应与发货记录一致，零单也有汇总。历史任务不会在升级后补发。
- 投递失败可在微信 worker 日志按 `wechat.notification_failed` 和事件 ID 定位。余量读取或推送失败时，仅失败组件当天每隔 15 分钟重试，最多重试 3 次。发货汇总每 15 分钟重试，截止任务结束后 24 小时。相同事件重用 `Idempotency-Key`。接收方已收件但回执丢失时，能否消除重复消息取决于接收方是否支持该键。
