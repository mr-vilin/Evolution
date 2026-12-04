# 京东 Token 接收与迁移 0031

## 配置和接入

1. 在目标环境的密钥管理工具中生成 32 字节密码学随机数，采用无填充 Base64URL 编码，保存为应用环境变量 `JD_CALLBACK_KEY`。服务接受 32–128 位 URL 安全字符。不同环境使用独立值。保留现有 `SESSION_SECRET`，当前 Token 的加密密钥由它独立派生；轮换前备份并安排重新接收或重加密。
2. 配置统一 HTTPS 域名，使 `POST /callbacks/jd/token/<JD_CALLBACK_KEY>` 转发给 Evolution 应用。完整地址授予推送权限，只在部署密钥管理和京东平台注册时使用。反向代理、WAF、APM 和开发服务器应屏蔽该路径参数、请求正文与请求头中的 Referer。项目生产 Uvicorn 已关闭访问日志。
3. 数据迁移及应用发布完成后，在京东创建应用时填写该 HTTPS 地址。首版通过地址密钥控制接收，不能证明发送方身份。缺少或错误的地址密钥返回 404；轮换地址密钥需先确认京东允许更新已登记的 URL。
4. 后台进入“系统管理 → 京东授权”。授权范围暂按区分大小写的 `appkey` 和 `venderId` 判定。支持 UTF-8 URL 编码表单的 `token` 字段、JSON 单对象、数组和 `{"token":[...]}`，数组元素可为对象或 JSON 字符串。有效载荷使用合法 JSON。应用密钥及其他未使用字段丢弃。真实平台报文、invokeId 语义和来源签名待联调核实。

## MySQL 8.4 迁移

执行前按环境核对目标库、`SELECT version_num FROM alembic_version` 为 `0030_change_field_labels`，连接为 utf8mb4 / utf8mb4_general_ci，两张新表均不存在。备份数据库并演练恢复后，按项目迁移流程执行 `alembic upgrade 0031_jd_tokens`。

执行后核对 `SHOW CREATE TABLE jd_authorization` 和 `SHOW CREATE TABLE jd_push_record`，检查 InnoDB、排序规则、全部中文字段备注及推送历史的 (scope,id) 索引。核对版本为 0031_jd_tokens、应用就绪探针通过。若建表中断，先检查两表、索引及版本，将部分完成的结构恢复到执行前快照，再重试。降级会删除两张表，须先停止回调写入并备份授权、历史及对应密钥，再按已授权流程回退应用和数据库。

## 验收

用测试应用推送，核对 HTTP 200 和 `{"code":"0","msg":"success","data":""}`。详情页可按授权查看接收结果，全局历史可查无归属的解析失败。重复、旧推送和同时间戳冲突保留当前值并确认接收。格式错误或无效批次返回 HTTP 400，数据库保存失败返回非成功回执。首次平台联调以页面的接收时间、处理结果与实际回执核对。
