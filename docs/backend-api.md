# 后端 API 契约

本契约供管理前端、飞书适配器和只读下游共同使用。公共 API 和管理 API 的成功响应使用 `{"data": ..., "meta": ...}`，失败响应使用 `{"error":{"code":"...","message":"..."}}`。日期时间均为 UTC ISO 8601；来源 ID 区分大小写。

## 鉴权

- `/api/v1/**`：组织只读接口使用 `Authorization: Bearer <client_id>.<secret>`。密钥创建或轮换时只返回一次，数据库仅保存哈希。
- [SVG 收件](svg-inspections.md)仅开放 `POST /api/v1/svg-inspections`，使用专属上传 Key，和组织只读凭据隔离。管理入口为 `/admin/api/svg-inspections`。
- `/admin/api/**`：`session` HttpOnly 会话 Cookie。所有写请求还必须带 `X-CSRF-Token`。升级后，已有管理端登录需重新通过飞书登录获取 `session`。
- `GET /admin/auth/login`：创建十分钟一次性持久 state，设置 `oauth_state` Cookie，并 302 跳转飞书 OIDC 授权入口；身份配置缺失时返回 `503 IDENTITY_NOT_CONFIGURED`。
- `GET /admin/auth/callback?code=&state=` 校验 state 与浏览器 Cookie、兑换应用身份 OIDC token、读取用户身份并核对租户和管理员白名单。成功设置 Secure/HttpOnly 会话、CSRF 和管理员展示资料 Cookie。已初始化时跳转 `/organization`，否则跳转 `/initialize`。CSRF 不进入 URL。
- `GET /admin/auth/session` 返回 `open_id`、`csrf_token`、`initialization_complete` 和可选的 `profile`，沿用 `data/meta` 外壳。资料来自当前会话的飞书登录，`profile.name` 和 `profile.avatar_url` 均可为 `null`。接口要求有效会话与匹配服务端会话哈希的 `csrf` Cookie，响应 `Cache-Control: no-store`。`admin_profile` 签名绑定当前会话，其路径和安全属性与 `csrf` 相同，即 `/admin/auth`、Secure、SameSite=Strict、HttpOnly。已有会话可继续使用，下次飞书登录时取得资料。
- `POST /admin/auth/logout` 校验 CSRF，撤销会话并清理 `session`、`csrf`、`oauth_state` 和 `admin_profile`。
- 数据库首次使用时绑定 `FeishuConnection(app_id,tenant_key)`；之后更换应用或租户复用该数据库将返回 `503 CONFIG_BINDING_MISMATCH`，worker/listener 同样拒绝启动，不覆盖原绑定。
- `LoginIdentity(open_id,user_id,tenant_key)` 首次绑定后不可覆盖。后续映射不一致拒绝登录，返回 `LOGIN_IDENTITY_MISMATCH`，安全审计独立提交且只记录固定错误码。明确 inactive 员工拒绝新 OAuth 登录（`EMPLOYEE_INACTIVE`）；其已有会话在同步发布事务中全部撤销，会话鉴权也实时检查明确 inactive。pending/unreadable 不视为离职，白名单不因该流程被自动删除。
- 管理员身份每次请求查询数据库白名单。删除白名单或撤销会话后立即失效；机器凭据不能调用管理接口。

## 公共读取

| 方法 | 路径 | 参数与返回 |
| --- | --- | --- |
| GET | `/api/v1/status` | 初始化状态和兼容期覆盖字段，`meta` 含世代、版本及最近全量完成时间 |
| GET | `/api/v1/departments` | `parent_id`、`root_id`、`include_descendants`、`include_inactive`、`limit`、`cursor`、`dataset_epoch`、`data_version` |
| GET | `/api/v1/departments/{id}` | 已知失效部门仍返回；未知 ID 返回 404 |
| GET | `/api/v1/employees` | `department_id`、`include_descendants`、`store_id`、`primary_store_id`、`include_inactive` 及分页版本参数 |
| GET | `/api/v1/employees/{id}` | 部门关系、全部门店、主门店和 `primary_store_status` |
| GET | `/api/v1/stores` | `include_inactive` 及分页版本参数 |
| GET | `/api/v1/stores/{id}` | 当前或历史门店资料；未知 ID 返回 404 |
| GET | `/api/v1/stores/{id}/employees` | `membership=all|primary`、`include_inactive`、`cursor`、`dataset_epoch`、`data_version` |

列表 `data` 为数组。`meta` 结构：

```json
{
  "dataset_epoch": "EpochA",
  "data_version": 42,
  "coverage_status": "complete",
  "last_full_sync_at": "2026-09-15T02:00:00Z",
  "next_cursor": "opaque-or-null"
}
```

跨端点或跨页拉取应把首页的 `dataset_epoch` 与 `data_version` 传给后续请求。版本变化返回 `409 DATASET_CHANGED`；尚无成功版本返回 `503 INITIALIZATION_INCOMPLETE`。

`data.coverage_status` 和 `meta.coverage_status` 已弃用，兼容期维持现有取值。`complete` 表示系统按原有条件通过校验。读取全员的判断需要来自飞书返回范围之外的独立名单。下游以 `initialization_status` 判断初始化状态，用 `last_full_sync_at` 读取最近全量完成时间，并结合返回对象自身的 `sync_quality` 判断所用资料。

员工的 `primary_store_status`：`resolved`、`not_in_store`、`unknown`、`inconsistent`、`inactive`。数组顺序不表达主归属。

### 成员企业邮箱

成员列表和详情继续返回 `email` 和 `field_readability.email`。初始化、手动全量、定时核对与事件回查只从飞书用户详情的 `enterprise_email` 取值。企业邮箱可缺省，工作邮箱 `email` 不参与补值。

| 飞书详情结果 | 接口 email | field_readability.email |
| --- | --- | --- |
| 有效地址 | 去除首尾空白的地址，最多 254 字符 | readable |
| 空字符串、全空白或 null | null | readable |
| 省略该字段 | null | not_collected |
| 类型、长度或格式异常 | null | unreadable |

详情请求失败时保留上次成功同步的结果。手机号和其他资料仍按各自规则处理。数据库沿用 `employee.email`，内部以 `field_readability.enterprise_email` 标识新来源。只有旧标记的记录在重新采集前返回 null 和 not_collected。历史变更不重写，企业邮箱的新变更使用 `enterprise_email` 对应的显示名称。

升级前确认企业已启用飞书邮箱，并用应用身份抽查已配置企业邮箱的成员。核对[用户详情](https://open.feishu.cn/document/server-docs/contact-v3/user/get)和[员工信息变更事件](https://open.feishu.cn/document/server-docs/contact-v3/user/events/updated)各自的字段权限与通讯录范围。升级后执行一次全量同步，核对有值、可读空值、未采集、不可读和请求失败的数量。字段省略无法单独证明未填写或权限不足。

## 管理端

### 成员席位

管理员登录后，`GET /admin/api/employees/{employee_id}` 在原有 `data` 中返回 `seat_names` 和 `field_readability.seat_names`。人员列表、公开目录和 Agent 人员查询不增加这两个字段。席位仅供展示，不参与角色或权限分配。

初始化、全量、子树同步和人员事件回查复用[飞书用户详情](https://open.feishu.cn/document/server-docs/contact-v3/user/get)。应用需具备 `contact:user.assign_info:read`（查询用户席位信息）及相应通讯录范围。逐项读取 `assign_info` 中的 `i18n_name.zh_cn`，中文名为空时用 `product_name`，去除首尾空白后去重、排序。人员档案不保存席位编号、许可标识或有效期。

| 飞书详情 | seat_names | field_readability.seat_names |
| --- | --- | --- |
| 有可用名称 | 例如 `["会议", "旗舰版"]` | readable |
| 空数组 | `[]` | readable |
| 字段省略或尚未采集 | `null` | not_collected |
| 非数组或非空数组中无可用名称 | `null` | unreadable |

已核对身份的详情不再提供席位时清除旧值。详情请求失败或身份不匹配时保留上次结果。直接处理离职事件时撤下当前席位，不从离职快照恢复。席位变更跟随现有组织变更记录提交。字段缺省不能单独判定授权状态。存量人员在[迁移 0043](../deploy/migrations/0043-employee-seats.md)和全量同步后更新。

### 初始化向导

- `GET /admin/api/initialization` 返回流程阶段、步骤检查结果、非敏感字段映射及 `configuration`。`configuration.storage` 提供任务队列锁和同步 Worker 租约记录的存在状态。`configuration.feishu` 提供中间脱敏后的应用 ID 和租户标识、App Secret／登录回调／会话签名密钥是否配置、飞书应用与租户是否匹配当前数据库绑定。标识缺失时返回 `null`，密钥及登录回调原值始终留在服务端。该接口仅管理员可访问，响应 `Cache-Control: no-store`。
- `PUT /admin/api/initialization/settings` 保存非敏感字段映射，并使已保存的预检结果失效。向导随后从第一步重新检测。`POST /admin/api/initialization/checks/{step}` 仍由服务端校验前置步骤及实际检测结果。

### 同步任务

- `POST /admin/api/sync/jobs`：`{"type":"full|subtree|reconcile","root_department_id":"..."}`，返回 202。相同活动范围返回原 `job_id` 且 `reused=true`。
- `GET /admin/api/sync/jobs/{job_id}`：返回 `phase/status/attempt/error_code` 与 `progress={phase,departments_processed,employees_processed,departments_total,employees_total}`。未开始的计数和未知总量为 null；采集中的已处理数量来自真实候选记录，不能据此伪造百分比。阶段为 `scopes/departments/employees/collected/published/collection_failed`，后台持续持久更新。
- `GET /admin/api/sync/jobs/{job_id}/progress` 返回基本信息、状态与进度。客户端用 `attempt`、`result_revision` 和任务结束状态判断何时更新表格。发布版本在结果批次提交时递增。
- `GET /admin/api/sync/jobs/{job_id}/results` 使用管理员会话。支持 `object_type`（`employee` 或 `department`，默认 `employee`）、`change_type`（`changed|unchanged|create|update|delete`，省略为全部）、`status`（对象处理结果，`succeeded|failed|pending`，省略为全部）和 `keyword`（按名称或对象 ID 包含匹配，最长 255 字符）。各条件取交集，待处理包括尚未成功或失败的明细。先筛选，再按明细 ID 顺序返回结果，仅由日志产生的对象按首条日志提交时间和 ID 追加。`page` 从 1 开始，`page_size` 默认 20、最大 100，超出末页时回到最后一页。`meta` 返回 `total`、`requested_page`、`page`、`page_size`、`object_counts`、`attempt`、`result_revision` 和 `status`。成员和部门总数覆盖本任务的完整结果。每行返回记录 ID 及 `has_raw_changes`。
  - 成员的 `object_name` 依次取任务明细姓名、同一任务的历史变更姓名、员工档案姓名和对象 ID。关键词按返回的名称及对象 ID 匹配。查询不会回写历史明细。
- `GET /admin/api/sync/jobs/{job_id}/results/raw` 接受 `object_type` 和 `object_id`，返回该任务及对象关联的原始变更数组，成员含部门归属记录，按提交时间和 ID 排序。服务端按当前手机号可读性处理历史值。上述三个查询在任务不存在时返回 `404 SYNC_JOB_NOT_FOUND`。
- `POST /admin/api/sync/jobs/{job_id}/retry`：仅失败任务可重试，返回 202；其他状态或同范围已有活动任务返回 409。

worker 通过 `SqlSyncJobRepository.claim_next()` 认领任务；全局租约、任务租约世代与发布事务防止过期 worker 覆盖数据。失败采集最多自动执行五次，间隔从 30 秒开始指数退避；达到上限后可由管理接口重试。所有全量任务均回查旧对象，子树任务也回查先前子树内已移动对象；缺失或不可读的详情保留旧事实并标记 `pending_verification`，不猜测离职或删除。

#### 员工详情重试与失败排查

全量同步、全量校准、子树同步和飞书事件回查读取 `GET contact/v3/users/{user_id}` 时，每名员工最多请求 3 次（首次加 2 次重试）。单人重试不增加任务的 `retry_count`，同一员工在本轮任务中只统计一个最终结果。初始化继续使用独立的请求策略。登录、令牌获取和其他写操作不套用单人重试。

- 超时、网络错误、远端协议错误、HTTP 429、飞书 99991400 以及 HTTP 500、502、503、504 可重试。无等待提示时按 1 秒、2 秒退避，分别追加 0 至 250 毫秒随机延迟。同时收到 `Retry-After` 与 `X-Ogw-Ratelimit-Reset` 时采用较长值。
- 同一人从首次请求开始有 60 秒的重试预算。HTTPX 各阶段超时不超过 20 秒，按剩余预算缩短。等待时间不足、预算耗尽或执行租约失效时停止追加请求。权限不足、额度耗尽、其他业务拒绝、响应格式或员工标识异常均不重试。
- 在同步任务详情中选择「成员」，清空默认的「有变化」筛选，再选择处理结果「失败」，查看处理结果旁的错误提示。详情请求失败时，`error_message` 提供原因、实际请求次数和诊断编号，有响应时附 HTTP 状态和可用的飞书错误码。历史记录若只有通用校验文案，按已知错误码解释，不补写历史请求状态或次数。
- 管理员可查询 `GET /admin/api/change-logs?object_type=feishu_request&job_id={job_id}`，加 `object_id={诊断编号}` 可查看一次读取的各次尝试。按 `meta.next_cursor` 翻页。普通同步的其他飞书请求失败也会记录，事件回查在数据库中按 `change_log.event_id` 关联。
- 诊断存入现有 `change_log`，来源为 `worker`。同一次读取共用随机 `trace_id`，`after.attempt` 表示任务或事件轮次，`after.request_attempt` 表示单次读取内的请求序号。`outcome` 为 `retry`（失败后计划重试）、`failed`（请求最终失败）或 `recovered`（重试取得有效详情）。首次成功不写诊断。请求恢复后仍需通过员工字段和关系校验。
- 按 UTC 时间、接口模板、耗时、异常类型、HTTP 状态、飞书码、`request_id` 和 `log_id` 排查。无响应时相应字段为空。诊断不保存真实员工 URL、员工资料、令牌或原始报文，不计入组织变更和业务数据版本。保留同一数据库更换应用容器即可继续查询，无需新表或挂载目录。诊断使用独立事务，写入失败时运行日志记录 `feishu.diagnostic_write_failed` 和诊断编号，可能缺少持久记录，不因此重放业务。

- `GET /admin/api/sync/events?status=&limit=&cursor=`：事件可见性接口，返回 `event_id/event_type/object_id/status/attempts/received_at/error_code`，不返回原始载荷。事件按 ID 稳定分页。管理端页码模式使用 page（从 1 开始）和 limit，支持 event_type、status、keyword（事件或对象 ID 前缀）、received_after、received_before（含时区）以及 sort=asc|desc（默认 desc），按接收时间和事件 ID 稳定排序，返回 meta.total_count。页码与 cursor 互斥。
- 列表另支持 `object_type=employee|department` 和精确匹配的 `object_id`，总数按事件 ID 统计。
  - `keyword` 同时支持按「对象」列的当前成员姓名或部门名称做包含匹配。页码和游标模式均先筛选再分页，保留事件 ID 和对象 ID 前缀匹配。关键词去除首尾空白，`%` 和 `_` 按普通字符处理。
- `GET /admin/api/sync/events/{event_id}` 需要管理员会话。版本 2 返回首次投递的脱敏正文、字段差异及处理方式。差异项省略的 before 或 after 表示该侧未提供，显式 null 和空数组按原类型返回。自定义字段按 ID 对齐。成员事件的 `field_labels` 通过 `custom_attrs.<字段 ID>` 返回事件两侧已配置的字段名称，优先使用对应 ID 的自定义标签，再按当前门店属性、权限角色映射解析。界面按两侧原始快照逐项展示，未映射时使用事件中的名称或字段 ID。成员事件的 `department_change` 提供归属对比，`before` 和 `after` 各包含 `{id, name, primary}` 数组，主部门排在最前。名称取自当前本地部门目录，查不到时显示飞书部门 ID。没有可展示的归属变化时返回 `null`。原始 `orders` 和 `department_ids` 可从事件载荷读取。版本 1 展示旧收件箱摘要。不存在的事件返回 404 EVENT_NOT_FOUND。
- `POST /admin/api/sync/events/{event_id}/retry`：CSRF 保护；有对象 ID 的失败事件重新排队，返回 202 并事务审计；缺失对象 ID 或非失败状态返回 `409 EVENT_NOT_RETRYABLE`。字段缺失事件和待核实事件不会静默丢弃。
- 已核实的姓名、职位、部门名称、负责人和完整关系可以在发布事务内直接更新。可识别的离职和部门删除沿用关系停用和会话撤销流程。员工建档需要从详情取得可读手机号，事件证据仅保存手机号脱敏标记。缺失信息、旧版事件、迟到或冲突触发详情核对。待核对对象保留已知资料，事件可重试。权限范围变化触发全量核对。
- `processing.method` 区分 event（事件直更）、detail（详情回查）、reconcile（全量核对）。有实际更新时，`processing.committed_at` 记录本地生效时间。管理端关联变更展示已记录的原值，手机号受当前可读性限制。历史邮箱按原记录展示，首次替换旧工作邮箱时标注「工作邮箱 → 企业邮箱」。worker 配置 `FEISHU_EVENT_DETAIL_FIELDS` 可按飞书字段名恢复详情回查，多个字段以逗号分隔，`*` 对全部事件生效。

### 连接与每日核对

- `GET /admin/api/status` 即使初始化未完成也提供管理诊断。`data.connection={status:'normal|warning|disconnected|unconfigured',checked_at,last_event_received_at,monitoring_started_at,elapsed_minutes,normal_minutes,disconnect_minutes,app_id_masked,tenant_key_masked,scopes:string[]}`；`last_event_processed_at` 为最近成功处理事务的 UTC 时间，`failed_event_count` 为失败事件数。
- `data.sync_summary.latest_job` 返回最近创建的同步任务的 `job_id` 和 `status`，暂无任务时为 `null`。`pending_object_count` 统计当前已发现且待核实的部门或人员。已存在的记录和待核实事实按对象类型及 ID 去重，分批发布结束后仍可能有待核实对象。
- `GET /admin/api/sync/preflight` 的 `ready` 根据数据库结构、飞书绑定和初始化状态计算。`checks.coverage_accepted` 是弃用兼容字段，供现有调用方迁移。
- 首连无公开确认通知，因此初始状态 degraded；合法事件入箱或 SDK 公开重连成功 hook 提供最近连接证据。90 秒无新证据时退回 degraded，不能把进程存活当 connected。`scopes` 是部署者声明的已授权 scope 名称，不能当作接口验证过的权限清单。
- `data.coverage_acceptance` 是弃用兼容字段，返回 `reference`、`all_members_verified`、`departmentless_verified`。存在持久验收记录时附带 `accepted_by` 和 `updated_at`。授权范围变更继续触发重新核对，并使旧验收依据失效。兼容期内可用下述 CLI 记录新依据。
- `GET /admin/api/sync/pending-objects` 返回去重待核实对象类型、ID、名称、原因编码及时间。
- `GET /admin/api/settings/event-monitor` 读取正常及断开时限（分钟），默认 60/180。同路径 `PUT` 要求管理员写权限，断开时限大于正常时限，保存后立即生效。
- `GET /admin/api/settings/reconcile-schedule` 返回 `{data:{enabled,local_time,timezone,updated_at},meta:{}}`。默认 `true/03:00/Asia/Shanghai/null`。
- `PUT` 同路径接受 `{enabled:boolean,local_time:'HH:mm',timezone:'Asia/Shanghai'}`，须 CSRF；无效参数返回 `422 VALIDATION_ERROR`，设置与审计同事务。worker 实际读取此配置，日任务与北京时间日期去重标记在同一事务持久化。启动与长连接恢复均安排幂等全量核对。

覆盖重新验收由具备部署主机及数据库配置权限的运维人员在 `backend` 目录执行：

```powershell
./.venv/Scripts/python.exe -m app.sync.coverage --reference "企业验收记录-2026-09-15-02" --actor "operator:运维人员" --all-members-verified --departmentless-verified
```

执行前须核验已发布应用的全部成员权限、无部门员工覆盖并准备真实验收依据；不要在 reference 中填写 secret/token。CLI 校验数据库组织绑定，在同一事务保存依据、清除失效标记、记录审计并新建 reconcile 任务，返回 `job_id/status=queued`。覆盖仍为 unknown，只有重新验收之后开始的完整采集才可恢复 complete；旧的在途采集不能恢复。worker 每轮读取持久记录，无需重启才能生效。

未解析的新部门及依赖它的新事实保存在内部 `org_pending_fact`，不向部门/员工正常列表发布虚构 active 占位。已有事实和关系原样保留、质量降为 pending；新祖先缺失时主门店为 unknown。后续全量任务回查这些稳定来源 ID，详情明确后再原子发布并清理 pending。未解析候选永远不等于离职或删除。

可信离职生命周期与部门关系完整性分开处理：详情来源 ID 匹配且 `is_resigned/is_exited` 明确为布尔 true 时，即使部门关系字段缺失或新部门/父链不可读，仍发布 inactive、结束全部当前活动关系/门店归属并撤销关联管理员会话，以上与日志及版本同事务。已有员工保留最后已知姓名、来源 ID 与历史部门关系；未解析的新关系留在 pending。新员工仅保存已确认的身份资料和 inactive，缺失部门不造假。生命周期缺失、字符串 true、请求 ID 不符或详情失败都不能推断离职。

部门详情 ID 匹配且 `is_deleted` 明确为布尔 true 时，已有部门删除同样独立于父引用可读性发布；父引用缺失或未知时保留最后已知名称/父引用，并保留未解析候选。删除同事务结束该部门直接当前人员关系，其他兼职关系、员工本人状态及管理员会话不变；不级联推断子部门删除。门店派生及展示依据遇 inactive 节点停止，不能越过旧父链。后续员工详情引用已删除部门不能重新激活该关系；须先明确恢复部门、再取得可信员工关系回查才恢复。未知新部门的父引用不可读时继续隔离，不能编造根部门关系。

### 门店

- `POST /admin/api/stores/batch/preview`：请求为 `{"data_version":42,"changes":[{"department_id":"DepA","is_store":true,"store_code":"A-01","notes":"..."}]}`。返回规范化 changes 与 `affected_employee_count`。
- `POST /admin/api/stores/batch/apply`：请求同 preview；在锁定版本的事务中保存门店资料、编码保留、员工门店投影、变更日志并递增版本。没有业务变化时版本不递增。
- `PATCH /admin/api/stores/{store_id}?data_version=42`：body 为单项 change；路径 ID 必须与 `department_id` 相同。

仅 `is_store`、`store_code`、`notes` 可写。编码会去除首尾空格，空串转为 null；编码按大小写敏感方式永久保留给原部门。虚拟根和失效部门不能新设为门店。preview 后版本变化时 apply 返回 409。

### 日志与安全设置

- `GET /admin/api/organization-changes`：组织变更专用查询，沿用管理员会话认证。必选单一对象类型 `employee|department`（默认 employee），可按 `object_id/event_id/keyword/source/action/actor/committed_after/committed_before` 查询；event_id 精确匹配，用于在飞书事件详情中查询关联组织变更。来源可选 `initialize|full|subtree|reconcile|event`，操作可选 `create|update|deactivate|reactivate`。时间需要带时区。按提交时间、日志 ID 倒序，`page` 从 1 开始，`page_size` 默认 20、上限 100。全部视图 `view=all` 返回对象名称、任务或事件 ID、来源、执行人、变更类型及 changes 字段差异，并附 department_change（完整有效部门前后集合及主部门标记）、raw_records（关联原始变更前后 JSON）和执行人头像信息。部门负责人字段 `leader_user_id` 的差异保留原始 ID，并在数据库存在对应人员时附加 `before_person` 或 `after_person`，各包含当前人员姓名 `name` 和可空头像地址 `avatar_url`；`view=grouped` 以对象 ID 分组，返回每组 total、最近五条 records，按最近变更时间倒序。两种视图均通过 meta.total 返回分页总数。无法确定的历史来源返回 null。员工关系记录合并为员工变更，查询忽略仅涉及同步质量等内部状态的记录。
- `GET /admin/api/change-logs`：参数 `object_type/object_id/source/job_id/actor/action/committed_after/committed_before/limit` 与数字文本 `cursor`。响应 `meta.next_cursor` 统一为 `string|null`，后续请求可直接传回；不返回 JSON 数字游标。`action=create|update|delete` 根据 before/after 是否为空分类；事实从 active 改 inactive 仍为 update。时间必须带时区，转换为 UTC 后按包含边界过滤；返回 before/after、action、actor、job_id 和 committed_at。
- `GET /admin/api/admin-allowlist`；`POST /admin/api/admin-allowlist` body `{"open_id":"ou_..."}`；`DELETE /admin/api/admin-allowlist/{open_id}`。删除会在同一事务撤销该身份的活动会话，删除最后一名也立即生效。添加、删除与脱敏日志同事务提交。
- `GET /admin/api/api-clients`；`POST /admin/api/api-clients` body `{"name":"薪资系统"}`；`POST /admin/api/api-clients/{client_id}/rotate`；`POST /admin/api/api-clients/{client_id}/revoke`。创建与轮换响应包含一次性的 `secret`；列表、后续查询和日志不返回 secret 或哈希。轮换在一个事务中锁定并撤销旧凭据、创建新凭据和写审计，任一步失败整笔回滚。

管理页面读取使用 `/admin/api/status`、`/admin/api/departments[/{id}]`、`/admin/api/employees[/{id}]`、`/admin/api/stores[/{id}]`、`/admin/api/stores/{id}/employees`，参数和响应字段与同名公共接口一致。部门含 `path/is_store/store_code`。员工含部门关系和主门店解析状态。门店含 `path/employee_count/primary_employee_count`。同步任务列表为 `GET /admin/api/sync/jobs?status=&limit=&cursor=`，按 `(create_time,id)` 倒序稳定分页，读取任务无需 CSRF。管理端支持 `page`、`limit`、`keyword`（任务名称或 ID 前缀）、`sort=asc|desc`，返回 `meta.total_count`，状态筛选支持 `completed_with_errors`。使用 `page` 时可通过 `sort_by` 选择排序字段，默认为 `create_time`，也可选 `started_at`（开始时间）或 `finished_at`（结束时间）。空时间排在末尾，同一时间按任务 ID 同向排序。同步任务列表、详情、重试及初始化进度中的任务时间字段统一为 create_time、update_time，原 created_at、updated_at 字段已迁移。

部门对象统一返回 JSON 布尔字段 `is_root`。ID 为 `0` 的「本组织」取 `true`，顶层业务部门及其下级部门均取 `false`。这适用于公共及管理部门接口、组织工作台、员工响应中的 `departments`，以及 MCP 的 `find_departments`、`get_department` 和含部门对象的员工工具。升级时将客户端读取的 `is_virtual_root` 改为 `is_root`。

部门另含 `notes`，供编辑保留原备注。员工保留 `department_ids/store_ids/primary_department_id/primary_store_id`，并增加 `departments`（完整部门展示字段，path 为根到部门的名称数组）和 `stores=[{id,name,is_primary,path,path_names}]`。门店 `path` 为员工所属部门向上至最近门店的 ID 数组，`path_names` 为对应名称；主门店优先展示主部门的派生路径。所有这些依据在同一数据版本事务内读取。

门店 PATCH 中省略 `store_code` 或 `notes` 表示保留原值，显式 `null` 表示清空该字段。`is_store=false` 始终保留历史编码和备注。

所有响应时间均明确序列化为 UTC（ISO 8601 `+00:00`，与 `Z` 等价）；浏览器再按北京时间展示。

## 健康检查

- `GET /health/live`：无任何业务配置也返回 200，用于进程存活检查。
- `GET /health/ready`：验证数据库连接；未配置返回 `503 DATABASE_NOT_CONFIGURED`，不可达返回 `503 DATABASE_UNAVAILABLE`。初始化状态由 `/api/v1/status` 表达，不阻止 HTTP 进程启动。

## 常用错误码

| HTTP | code | 含义 |
| --- | --- | --- |
| 401 | `UNAUTHORIZED` / `ADMIN_SESSION_REQUIRED` | API 凭据无效或缺少管理员会话 |
| 403 | `CSRF_REQUIRED` | 管理写请求缺少或使用无效 CSRF |
| 404 | `*_NOT_FOUND` | 稳定 ID 从未出现 |
| 409 | `DATASET_CHANGED` | 世代或版本变化，整轮重试 |
| 409 | `JOB_NOT_RETRYABLE` | 任务当前不能重试 |
| 422 | `VALIDATION_ERROR` / `INVALID_JOB_SCOPE` | 参数或任务范围无效 |
| 503 | `INITIALIZATION_INCOMPLETE` | 尚无可用已提交数据版本 |
| 503 | `DATABASE_UNAVAILABLE` | 数据库连接、操作或超时故障；统一 JSON 响应，不含 SQL 或参数 |
| 500 | `DATABASE_ERROR` | 其他数据库操作异常；统一 JSON 响应 |

框架未知路由 404、方法不允许 405 同样返回 `error` JSON envelope。生产 SQLAlchemy engine 启用 `hide_parameters=True`；数据库异常处理器不输出异常原文、SQL 参数或连接信息。


## 内部 Agent 能力边界

`/internal/capabilities/**` 仅供可信 MCP sidecar 使用，不属于下游公共 API 契约。部署必须实施网络隔离，反向代理不得向公网或普通客户端公开 `/internal` 路径。服务令牌只授予可信 sidecar；持有令牌的服务可以声明主体与确认状态，应承担用户确认和身份核验责任。

配置 `AGENT_SERVICE_TOKEN` 为独立高熵服务令牌，`AGENT_ENVIRONMENT` 为 `production`（默认）或 `test`。未配置、空值或纯空白令牌均保持禁用。禁止记录 Authorization、服务令牌或飞书/数据库凭据原文。内部服务令牌、原只读 API 凭据与管理员 Cookie 互不替代。

每次请求必须携带以下可信请求头，sidecar 必须覆盖调用方提供的同名头，不能透传模型生成的身份声明：

| 请求头 | 约定 |
| --- | --- |
| `Authorization` | `Bearer <service token>`，使用专用服务令牌 |
| `X-Agent-Actor-Type` | `human_agent` 或 `ci_agent` |
| `X-Agent-Actor-Id` | 非空稳定主体 ID，最长 191 字符，不允许空白或控制字符 |
| `X-Agent-Environment` | 必须等于服务端配置的 `production` 或 `test` |
| `X-Agent-Run-Id` / `X-Agent-Case-Id` | 可选，提供时遵循主体 ID 字符规则 |
| `X-Agent-Identity-Encoding` | 可选，唯一支持 `base64url-utf8`；见下方身份编码约定 |
| `X-Agent-Approved` | 可选，只接受小写 `true` / `false`，默认 `false` |

以上头不得重复。缺/错/空 token、非法主体头或环境不匹配统一返回 `401 AGENT_SERVICE_UNAUTHORIZED`，身份校验通过前不构造业务 Runtime、不读取业务数据。可信身份有效但 Runtime 未配置时返回 `503 DATABASE_NOT_CONFIGURED`。body 中的 `actor`、`actor_id`、`environment`、`approved`、`token`、`approval_token` 等额外身份字段被忽略，不参与授权。

可信 sidecar 发送 `X-Agent-Identity-Encoding: base64url-utf8` 时，`X-Agent-Actor-Id`、以及存在的 `X-Agent-Run-Id` / `X-Agent-Case-Id` 必须统一先编码为 UTF-8 bytes，再使用规范的无 `=` padding 的 base64url ASCII 编码，以无损传输中文身份；actor type、environment、approved 保持原字面值。服务先验证独立服务令牌，再严格解码并校验原始 ID。重复或未知 encoding、混用原文、畸形/非规范 base64url、非法 UTF-8、解码后非法 ID 均返回固定安全 401。无 marker 的旧 ASCII 调用保持兼容，不猜测 Latin-1/UTF-8 修复。编码与身份头只能由可信服务构造，不接受模型选择。

生产 L2 写入（门店 apply、同步请求与重试）必须有可信 `X-Agent-Approved: true`，否则返回 `409 CONFIRMATION_REQUIRED`。L0/L1 查询和 preview 不要求确认。`ci_agent` 禁止访问 production；test 环境还要求以 `test-` 或 `test_` 开头的非空 run_id，并由能力门面核验实际测试数据库。

所有成功响应为能力结果的四字段对象：`{operation_id,data,observation,audit}`。组织读取、preview 和日志的 `data` 内部仍为 `{data,meta}`；同步/写入和回执查询返回安全回执状态、capability、job_id、提交世代/版本及摘要。`observation` 保留执行状态、事实质量与证据，不把请求已接受解释成已验证。失败仍为稳定 `error` envelope；歧义目标附安全 `candidates`。时间为明确 UTC ISO 8601。

以下路径均相对于 `/internal/capabilities`：

| 方法 | 路径 | 参数与行为 |
| --- | --- | --- |
| GET | `/status` | 数据与观察状态 |
| GET | `/departments` | `department_id`、`name`、`path`（名称路径以 `/` 分隔）至多一种定位条件；无定位条件为分页列表。另支持公共部门列表的筛选和分页版本参数 |
| GET | `/departments/{department_id}` | 按稳定 ID 读取 |
| GET | `/employees` / `/employees/{employee_id}` | 列表支持与公共员工列表相同的筛选及分页版本参数 |
| GET | `/organization/employees` 和 `/employees/{employee_id}` 的离职资料 | 仅管理员可读。明确离职且有记录时附加最近一次 `departure`，包含 `primary_department_id`、`departments`（id、name、path、is_root）、`job_title`、直属上级、成员类型、门店属性和权限角色的标识与名称、`source`（publication 同步快照或 history 历史还原）、`detected_at`（UTC 检测时间，非人事离职日期）。缺失字段为空，未记录时省略对象。当前关系、统计、公开 API 和 Agent 协议不变。 |
| GET | `/stores` / `/stores/{store_id}` | 列表支持 `include_inactive` 及分页版本参数 |
| GET | `/stores/{store_id}/employees` | `membership=all\|primary`、`include_inactive` 及分页版本参数 |
| GET | `/change-logs` | `object_type/object_id/source/job_id/actor/action/committed_after/committed_before/limit/cursor/dataset_epoch/data_version`；仅安全业务审计，时间范围必须带时区 |
| GET | `/sync/jobs/{job_id}` | 安全任务状态/明细，只附当前主体作用域的 operation_ids，不返回上游错误原文 |
| POST | `/stores/batch/preview` | `{changes:[...],expected_version:7}`；只预览 |
| POST | `/stores/batch/apply` | `{changes:[...],expected_epoch:"...",expected_version:7,idempotency_key:"..."}`；世代和版本都必填且同时匹配才能写入 |
| POST | `/sync/jobs` | `{job_type:"initialize\|full\|reconcile\|subtree",root_department_id:null,idempotency_key:"..."}`，返回 202；subtree 必须指定有效根，其他类型不带根 |
| POST | `/sync/jobs/{job_id}/retry` | `{idempotency_key:"..."}`，返回 202；仅可重试失败任务 |
| GET | `/operations/lookup?idempotency_key=...` | 丢失写响应时按当前主体/环境查询原回执；静态 lookup 优先于动态 ID 路由 |
| GET | `/operations/{operation_id}` | 按 ID 查询当前主体/环境的原回执；无权读取的回执与不存在回执均为 `404 OPERATION_NOT_FOUND` |

分页版本参数为 `limit/cursor/dataset_epoch/data_version`；日志 cursor 是绑定世代、版本与实际筛选的不透明字符串。跨页显式传回首页的世代与版本；旧整数游标或筛选变化返回 `400 INVALID_CURSOR`，版本/世代变化返回 `409 DATASET_CHANGED`。部门精确定位不支持 cursor；目标歧义返回 `409 AMBIGUOUS_TARGET`，不会自动选择候选。

门店 changes 为 `[{department_id,is_store,store_code?,notes?}]`，其中 `is_store` 必须为 JSON 布尔值。省略编码/备注保留原值，显式 null 清空；保留门店业务规则。apply 的 expected_version 必须为非负 JSON 整数，expected_epoch 必须非空，idempotency_key 为非空且最长 191 字符。相同主体/环境/幂等键及相同请求重放原回执，不再次写入；相同键但请求不同返回 `409 OPERATION_CONFLICT`。历史世代重放仍保留原提交证据，观察会说明当前世代差异。

写请求超时或响应丢失时，先以相同身份通过 operation_id 或原 idempotency_key 观察回执，再依据证据决定后续动作。不要生成新幂等键盲目重发写请求。现有普通管理 API 的请求与响应格式保持原约定。


## 腾讯云财务接口索引

前缀 `/admin/api/tencent`，仅当前管理员且组织初始化完成后开放；写操作继续要求会话与 CSRF。每个账号使用自身受控凭据，金额以十进制字符串返回。余额不落历史；成本任务 202 仅表示受理，需查询任务与逐次尝试。实际期间的起止时间包含明确时区偏移，执行与审计时间为 UTC。

| 能力 | 主要入口（相对前缀） | 详细契约与边界 |
| --- | --- | --- |
| 账号与凭据 | `GET /credential-options`；`GET/POST /accounts`；`POST /accounts/validate`；`PATCH /accounts/{id}` | [账号与余额实现](architecture/tencent-finance-implementation.md)、[维护与轮换](architecture/tencent-account-maintenance-implementation-2026-11-17.md) |
| 实时余额 | `GET /accounts/{id}/balance` | [余额实现](architecture/tencent-finance-implementation.md#t02实时余额issue-17) |
| 成本配置与任务 | `GET/PUT /accounts/{id}/cost-config`；`POST /accounts/{id}/cost-jobs`；`POST /accounts/{id}/cost-batches`；`GET /accounts/{id}/cost-jobs`；`GET /cost-jobs/{job_id}`；`POST /cost-jobs/{job_id}/rerun` | [完整月](architecture/tencent-cost-month-implementation-2026-11-17.md)、[恢复与尝试](architecture/tencent-cost-recovery-implementation-2026-11-17.md)、[月计划](architecture/tencent-cost-monthly-implementation-2026-11-17.md)、[日周计划](architecture/tencent-cost-daily-implementation-2026-11-17.md) |
| 已提交费用、看板与导出 | `GET /accounts/{id}/cost-periods/{period}`；`GET /accounts/{id}/cost-dashboard`；`GET /accounts/{id}/cost-export` | [看板验收与契约](architecture/tencent-cost-dashboard-acceptance-2026-11-17.md) |
| 手工核对与单日费用 | `POST /accounts/{id}/collection-reconciliations`、`GET /accounts/{id}/cost-calendar/{month}`、`POST /accounts/{id}/collection-daily-fills` | [账月覆盖与比较统一方案](architecture/tencent-data-collection-redesign-2026-12-05.md#账月覆盖与比较统一方案) |
| 历史范围 | `GET /accounts/{id}/cost-history`；`POST /accounts/{id}/cost-range-preview`；`POST /accounts/{id}/cost-range-batches` | [历史回溯与范围重拉](architecture/tencent-cost-history-implementation-2026-11-17.md) |

单日费用日历返回 `missing_dates`（日历缺口）、`fill_gap_dates`（当前补采用途的全部缺口）、`fillable_dates`（可提交补采的日期）及 `publish_billing`（该次补采可计入当月看板）。补采请求可附 `confirmed_dates` 和 `expected_publish_billing`。范围出现未确认的日期或用途变化时返回 `409 TENCENT_COST_DAILY_GAPS_CHANGED`，页面刷新后可重新确认。未结束批次的日期或用途与确认内容不一致时返回 `409 TENCENT_COST_DAILY_FILL_PENDING`。同一幂等键的重试继续复用已受理任务。

日参数仅用于 daily/weekly 模式；manual/monthly 采集完整到期月。小队列延期沿原父批次和冻结输入推进，延期、阻止和窗口外分别展示；周中发现不扩大上个周日的自动目标，人工范围仍按本次受理时刻。所有既有资格门槛拒绝均保留任务及尝试失败事实，不论尝试是否开始，均不使已提交完整费用失去可比性；真实来源采集失败仍按失败保留旧值并取消完整总额与比较资格。空月零值证明还须在采集和发布时处于实际来源窗口内。修复证据见[本轮审查验证](architecture/tencent-finance-review-fixes-2026-11-17.md)。

## 京东授权查询

以下接口使用管理员会话，成功响应均禁止缓存。

- `GET /admin/api/jd/authorizations` 返回当前授权列表和脱敏 token。
- `GET /admin/api/jd/authorizations/{scope}/token` 返回所选当前授权的 `data.token`。页面仅在管理员点击时请求，找不到授权时返回 404。
- `GET /admin/api/jd/history` 返回推送历史。`created_ms` 和 `expires_ms` 均为京东授权时间戳（毫秒）。到期时间依据同一请求内对应条目的签发时间和有效期计算，无法还原时返回 null。
