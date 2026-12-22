# 微信小程序后台数据与订单上报

2026-12-11 需求访谈记录。方案已收敛为一个页面，当前文档记录确认的业务规则、接口依据和待验证项。

## 单页方案

页面只承载已接入的小程序管理和当前小程序核心数据。页面顶部用单选按钮切换小程序，右侧提供“刷新”和“新增小程序”。

### 没有小程序时

显示空状态和“添加小程序”主按钮。添加表单包含小程序名称、AppID、access_token 获取方式，以及按方式出现的字段。

### 有小程序时

选中的小程序显示三个核心区块。

| 区块 | 内容 |
| --- | --- |
| 当前小程序 | 名称、AppID 后四位、当前连接状态，以及单选切换列表 |
| 用量 | 手机号快速验证组件、手机号实时验证组件的当前剩余用量。只有余量数值和更新时间，不展示 7 天／30 天历史图。 |
| 订单发货 | 开启订单功能后增加待发货数量。有执行记录时显示精简分页表格，保留停用前的历史。 |

页面打开、单选切换和手动刷新时查询选中小程序的数据。数据加载、失败和更新时间使用轻量状态提示，避免增加额外配置区块。

## 小程序登记

名称、AppID 和 token 获取方式始终必填。

- **URL 模式**：必填可从后端访问的公网 HTTPS 地址，后端以 GET 请求。默认不加授权信息，也可选填 Bearer Token。服务端校验 `success=true`、`code=200`、`result.appid` 与登记 AppID 一致，且 `result.accessToken` 非空。地址返回值没有声明过期时间，`timestamp` 不作为有效期。
- **密钥模式**：必填 AppSecret。后端建议使用微信稳定版普通模式，传 `force_refresh=false`，按微信返回的 `expires_in` 管理凭据。AppSecret 只在服务端保存，页面回显时隐藏。

### 小程序设置

「设置」和「添加小程序」弹窗分为「基础设置」「订单设置」「余量通知」三个标签页。弹窗高度受可用视口限制，内容独立滚动。切换标签保留输入，统一提交，校验失败时定位到错误字段所在页。基础设置可修改名称和 access_token 获取方式。取令牌地址默认显示 HTTPS 域名和脱敏的路径末尾。已配置的 Bearer Token 默认显示首尾各四位，长度不超过八位时显示四个星号。未配置时折叠输入框，可点击「配置 Bearer Token」展开。

管理员通过 `GET /admin/api/wechat/miniprograms/{appid}/settings` 读取设置和凭据遮盖值，通过带 CSRF 令牌的 `PATCH` 提交变更。省略的字段保留现有值。Bearer Token 传 `null` 时移除。取令牌地址换域名或端口时，已配置的 Bearer Token 需要重新填写或移除。新凭据通过连接校验后，名称、凭据与订单设置一起保存。接口和变更日志均只保留必要的配置状态。

### 消息通知

「组件用量」工具栏提供「通知总配置」。管理员通过 `GET /admin/api/wechat/miniprograms/notification-webhook` 读取 `configured` 和 `signature_enabled`，通过带 CSRF 的 `PUT` 提交 `url` 和可选 `signing_secret`。省略 `url` 可单独启用、更换或关闭签名，密钥传 `null` 时关闭签名，地址传 `null` 时清除整套配置。已开启签名时更换地址须同时提交新密钥或明确关闭签名。共用地址和密钥加密存储，接口和审计仅记录配置状态。

每次投递重新生成签名。飞书及兼容接口接收正文中的秒级 `timestamp` 与 `sign`，钉钉接收查询参数中的毫秒级 `timestamp` 与 `sign`。企业微信使用 URL 中的 `key`。原有仅配置地址的机器人默认关闭签名。

小程序登记及设置接口接受 `notifications.quick` 和 `notifications.real_time` 两个独立阈值，单位为次。省略组件时保留原值，显式传 `null` 时关闭对应提醒。`notifications.time` 为两个组件共用的北京时间（24 小时制 `HH:mm`），默认 `10:00`，PATCH 省略时保留。每天到点检查，严格低于阈值的组件当日各提醒一次，持续低位次日继续提醒。发货汇总跟随自动上报任务，以微信确认的订单数为准。配置步骤及重试规则见[通知验收说明](../../deploy/migrations/0038-wechat-notifications.md)。

沿用微信 worker 的小程序互斥锁。`quota_alerts` 保存通知时间和各组件最近一轮的日期、尝试输入与结果，旧数据未设置时间时使用默认值。`quota_check_at` 保存下一检查点的 UTC 时间。当天错过执行时，worker 恢复后检查当前业务日，跳过往日。幂等键按小程序、组件、北京时间日期生成。

### 订单发货选项

新增小程序时可以勾选“订单发货”，用于查看待发货数量。单独开启“自动上报发货”时填写以下配置，已有小程序可进入「设置」的「订单设置」调整。

| 配置项 | 要求 |
| --- | --- |
| 商品描述 | 必填，最长 120 个字，例如“煲珠公物料” |
| 每日执行时间 | 必填，北京时间，每天执行一次 |

一期固定统一发货、同城配送。后台任务到点查全待发货订单，发送前逐单复核状态。同一轮内按微信支付单号去重。由于微信接口不提供原子状态校验，外部系统在复核与发送之间上报仍存在并发窗口。任务记录按每次任务一行，列出开始时间、结束时间、状态、处理订单数、成功数、失败数和待核实数。上报超时或执行中断时先回查已开始处理的订单，无法确认的订单记为待核实。中断的执行记录保留，当天不再次发起上报任务。服务恢复后可以执行当天仍未开始的任务。新增或修改的时刻已经过去时，计划从次日起生效。

## 发货请求参数

| 字段 | 来源或固定值 | 说明 |
| --- | --- | --- |
| `order_key.order_number_type` | `2` | 使用微信支付单号 |
| `order_key.transaction_id` | 微信订单的 `transaction_id` | 逐单读取 |
| `delivery_mode` | `1` | 统一发货 |
| `logistics_type` | `2` | 同城配送 |
| `shipping_list[0].item_desc` | 小程序配置的商品描述 | 必填，最长 120 个字 |
| `upload_time` | 系统生成 | RFC 3339 时间 |
| `payer.openid` | 微信订单的 `openid` | 逐单读取 |

微信查询订单列表使用 `order_state=1` 获取待发货订单，使用 `has_more` 和 `last_index` 分页。发货信息录入后会推送给买家，每笔支付单完成发货后仅有一次重新发货机会。[查询订单列表](https://developers.weixin.qq.com/miniprogram/dev/server/API/order_shipping/api_getorderlist.html) · [发货信息录入](https://developers.weixin.qq.com/miniprogram/dev/server/API/order_shipping/api_uploadshippinginfo.html)

## 用量范围

本期只展示两个手机号组件的当前剩余用量。手机号快速验证组件的 SPU 是 `10000077`，手机号实时验证组件的 SPU 是 `10000086`。资源包接口返回资源包状态、容量和已用次数，可据此汇总有效资源包的剩余次数。[微信付费管理指南](https://developers.weixin.qq.com/miniprogram/dev/platform-capabilities/charge/#use) · [资源包用量接口](https://developers.weixin.qq.com/miniprogram/dev/server/API/charge/api_getusagedetail.html)

7 天／30 天逐日消耗和单个小程序的额外加急审核余量已从本期方案移除。页面不展示这两项，也不为它们保留配置入口。

## Token 影响说明

稳定版 token 与旧版 `getAccessToken` 凭据互相隔离。Evolution 获取稳定版 token 不会使原业务的旧版 token 失效。若其他系统也使用稳定版，普通模式有效期内重复获取会复用凭据。强制刷新稳定版会使旧 token 失效，持有旧值的后台请求可能失败，因此不使用强制刷新。[稳定版凭据](https://developers.weixin.qq.com/miniprogram/dev/server/API/mp-access-token/api_getstableaccesstoken.html) · [凭据使用说明](https://developers.weixin.qq.com/doc/oplatform/developers/dev/AccessToken)
