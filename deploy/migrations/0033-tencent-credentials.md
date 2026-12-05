# 0033 腾讯云账号凭据

适用于从 `0032_jd_push_body` 升级到 `0033_tencent_credentials` 的环境。执行前核对实际目标、应用及 worker 状态，备份数据库并保存旧镜像和配置。先在独立测试库演练恢复。当前业务约定没有使用中的旧账号，旧的凭据引用不参与新版本的腾讯云调用。

## 配置

在目标环境的秘密管理工具生成 32 个随机字节，按 URL-safe Base64 编码（含填充，长度 44）。也可在受控环境中使用 Python 的 `cryptography.fernet.Fernet.generate_key()` 生成。密钥存入 `TENCENT_CREDENTIAL_ENCRYPTION_KEY`，通过同一份环境配置提供给应用和费用 worker。单独备份此密钥，恢复数据库或替换容器后继续使用原值。变更加密密钥须先用原密钥解密并重新加密全部凭据，或安排管理员逐个重新录入。应用不读取旧的 `TENCENT_CREDENTIALS`。

## 数据库核对

```sql
SELECT DATABASE(), VERSION(), @@character_set_connection, @@collation_connection;
SELECT version_num FROM alembic_version;
SHOW CREATE TABLE tencent_account;
SELECT COUNT(*) AS registered_accounts FROM tencent_account;
SELECT COUNT(*) AS active_cost_jobs FROM tencent_sync_job WHERE status IN ('pending','running','retry_wait');
```

核对 InnoDB、utf8mb4、utf8mb4_general_ci 及现有 UIN 唯一索引。目标环境授权后，静默账号写入和费用任务，按项目迁移入口升级到 0033。新增三列使用一次 ALTER。既有行保留；旧账号如需再使用，可在原记录重新填写一对凭据。新登记账号仅使用密文与两项脱敏展示值，旧引用列继续保留以支持历史迁移核对。

升级后复查版本号、表结构、列备注及 UIN 唯一索引。先用授权的测试账号通过 HTTPS 登记，核对两项返回值都是前四位、四个星号及后四位，并验证重复登记返回 409。轮换失败后原账号应能继续查询。检查时无需查询密文或记录明文请求体。

## 恢复

若 ALTER 或版本写入失败，核对实际列与 Alembic 版本，使用升级前备份恢复或在确认实际状态后修复。回退应用前先静默写入和 worker。新凭据已经入库时，在线降级会阻止删除密文列。需要回到旧版时使用升级前数据库、镜像和环境配置恢复，单独评估升级后新增业务数据。空凭据库可在核实备份后降至 0032，再检查结构及旧应用就绪状态。
