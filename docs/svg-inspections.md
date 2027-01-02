# SVG 画面检测

管理员从「系统管理 → SVG 检测」查看收件、配置提示词和管理发送方。按每天 100 张以内设计，复用应用容器、MySQL 和后台进程监督。三方只负责上传，不开放结果查询和回调。

## 接入示例

在「发送方管理」填写系统名称并生成 Key。密钥仅显示一次，交由调用方的密钥管理系统保管。轮换后旧值立即失效，停用后可重新生成。上传 Key 与组织只读 API Key 不通用。

```bash
curl --request POST "$EVOLUTION_URL/api/v1/svg-inspections" \
  --header "Authorization: Bearer $SVG_UPLOAD_KEY" \
  --header "Idempotency-Key: poster-20261231-001" \
  --form "file=@poster.svg;type=image/svg+xml" \
  --form "sent_at=2026-12-31T09:28:00+08:00" \
  --form "reference_image=@reference.png;type=image/png"
```

使用 HTTPS 和 multipart/form-data，调用方不要自行拼接 boundary。示例中的最后一个参数可省略。

| 参数 | 规则 |
| --- | --- |
| Idempotency-Key | 发送方内唯一的业务提交号，1 至 128 个可见 ASCII 字符，不含空格。网络失败后保持原编号和输入重试 |
| file | 一张 UTF-8 静态 .svg，最多 5 MiB。禁止 DTD、脚本、动画、事件、foreignObject、外链和内嵌位图，引用仅允许文档内的 #id。最多 5 万个节点、100 层 |
| sent_at | 含时区的 ISO 8601 时间，入库精确到秒。列表按服务端收到请求的北京时间归档 |
| reference_image | 可选一张静态 PNG 或 JPEG，最多 5 MiB 和 1600 万像素，用于画面比较 |

原件和参考图写入私有 COS 且收件记录提交后返回 HTTP 202。示例回执如下。

```json
{"data":{"inspection_id":"b46364016db142449846a35511f39f5f","status":"accepted","received_at":"2026-12-31T01:28:01Z"},"meta":{"request_id":"e251569552164da8846f2c38b8fa3086"}}
```

- 同一发送方重复提交同名、同内容、同参考图和同一发送时间返回原收件编号。幂等依据随记录保留 365 天。每次请求产生独立的 `X-Request-ID`。
- 401 凭据无效，409 `SUBMISSION_CONFLICT` 表示编号冲突，409 `IN_PROGRESS` 表示正在接收。413 超限，415 非表单，422 字段或文件错误。429 表示同一发送方在一分钟内已新建 30 条收件，503 表示存储或数据库不可用。进行中、限流及服务暂不可用时退避重试，错误码见 `error.code`。
- 单请求上限为 10 MiB 加 16 KiB 表单开销。网关建议允许 11 MiB，另按来源限制连接数和请求速率。应用在读文件前验证上传凭据，储存摘要，审计仅保存请求 ID、身份、动作、路由模板、时间和状态等元数据。切勿记录 Authorization、图片正文或云服务凭据。

## 检测与查看

- 首次使用在「检测提示词」录入画面标准。未配置时照常收件、生成预览，显示「待配置」。首次保存后积压记录采用 V1。以后发布新版本只影响新收件。不同管理员并发编辑发生冲突时重新打开再保存。
- 预览由独立的 resvg 子进程生成，等比适配 1600 × 1600，Linux 限制 1 GiB 地址空间、15 秒 CPU，父进程最多等待 20 秒。应用只向浏览器返回预览 PNG、已校验的参考图或纯文本源码。标准字体为 Noto Sans CJK SC。特殊字体需有授权，在应用镜像的 /usr/local/share/fonts 下安装并刷新字体缓存。渲染时不下载字体或资源。
- 后台将预览图和可选参考图作为两张有明确顺序的图片发送到火山方舟。模型只按管理员发布的内容标准判定，系统限定输出格式。合格、不合格、待复核均保留模型结论、依据和问题，不支持人工改判。
- 每次领取有 5 分钟租约，过期可以接管，过期执行不能提交结果。临时错误在 30、60 秒后最多再试两次。技术异常显示「检测失败」，管理员可用原模型与原提示词重试。连接中断或超时可能产生重复推理费用。
- 默认查看北京时间当日收件，支持按接收日、发送方、结果和文件名前缀筛选，按发送或接收时间排序。点击缩略图可放大、对照、查看源码、原提示词及同页相邻记录。
- 管理接口统一使用 `/admin/api/svg-inspections` 前缀以及管理员会话。写入另需 CSRF。列表 GET 支持 day、sender_id、status、keyword、sort、order、page、page_size。详情 GET `/{id}`，文件 GET `/{id}/files/{preview|reference|source}`，重试 POST `/{id}/retry`。GET / PUT `/prompt` 使用 version 和 text，GET / POST `/senders` 查询或新增，POST `/senders/{id}/rotate` 或 `/revoke` 轮换或停用。

## 启用清单

1. 分别确认目标环境、版本、数据库备份和回退点。授权迁移前用 Alembic current 核对 0040，检查 MySQL 版本、InnoDB、utf8mb4_general_ci、UTC、四张 svg_ 表均不存在。审核 [0041 迁移](../backend/migrations/versions/0041_svg_inspections.py)，按[发布流程](../deploy/ENVIRONMENTS.md)授权迁移到 0041。核对 schema_check 和 /health/ready、表注释与索引。MySQL DDL 不能整体回滚，中断后先核对已建表及数据，禁止盲目重跑。只有四张新表全部为空时才可回退至 0040，有数据时先封存新增数据，按备份恢复方案处理。
2. 测试和正式环境可共用腾讯云私有 COS 桶。禁用公共访问和静态站点，设置 `SVG_COS_BUCKET`（含 APPID）、`SVG_COS_REGION`、`SVG_COS_SECRET_ID`、`SVG_COS_SECRET_KEY`。每个环境需显式设置 `SVG_COS_PREFIX`，测试填 `evolution/test`，正式填 `evolution/prod`，不加首尾斜杠。空值时收件返回 503，后台暂停处理；其他值无法通过配置校验。通过标准发布流程让配置生效。不要为选择 COS 目录改动 `AGENT_ENVIRONMENT`，它仍用于内部身份校验、操作确认和飞书令牌缓存。
3. **选用未开启版本控制且支持禁止覆盖写入的桶，在该环境专用前缀配置 180 天生命周期**，覆盖原件、参考图、预览及中断上传残留。上线前验证重复写同一预览时 `x-cos-forbid-overwrite: true` 返回 409 且原对象不变。应用自收件起满 180 天即拒绝文件读取，返回 410，实际清除由 COS 按各对象创建时间执行。后台空闲时分批清理满 365 天的检测及接口记录，发送方和提示词版本独立保留。
4. 设置 `SVG_ARK_API_KEY`，默认 `SVG_ARK_MODEL=kimi-k3-2-flash-261221`。使用北京地域火山方舟标准推理接口，部署前核对账号已开通模型、多图和 JSON 输出能力、配额及计费。不得将交互式编程订阅凭据用于无人值守检测。允许应用访问 COS 和 ark.cn-beijing.volces.com。未配置 COS 时上传返回 503，未配置方舟 Key 时仍可生成预览。
5. 通过现有 app 发布方式加载配置。后台入口为 `python -m app.svg_inspections.worker`，容器由 supervise 负责，本地分进程开发时单独启动。管理员完成初始化后，用非敏感样本分别验证单图、双图、幂等重试、密钥撤销、检测结果、中文字体和图片过期。用真实样本核对判定标准与费用后再接入业务流量。

### 共用桶的目录和权限

| 环境 | 应用配置 | CAM 对象范围（桶内） | 180 天生命周期前缀 |
| --- | --- | --- | --- |
| 测试 | `SVG_COS_PREFIX=evolution/test` | `evolution/test/*` | `evolution/test/` |
| 正式 | `SVG_COS_PREFIX=evolution/prod` | `evolution/prod/*` | `evolution/prod/` |

新收件写入 `<前缀>/年/月/日/发送方ID/收件编号/`，首次写入时目录自动出现。分别限定 GetObject、PutObject 权限，建议按环境分配凭据。若同一子用户能访问两个前缀，应用校验只能约束经本服务发出的请求。生命周期仅覆盖 SVG 专用目录，避免影响同桶其他文件。

升级时，先确认历史目录归属。测试可读取旧 `svg-inspections/test/`，正式可读取旧 `svg-inspections/production/`，支持为相应旧记录生成缺失的预览。需要保留旧目录的读写权限及过期规则直至历史文件到期。旧系统若使用了错误的环境标识，先核查相关记录，不能通过放开跨环境访问解决。变更桶或地域前需迁移历史对象。
