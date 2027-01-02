from datetime import date, datetime, time as time_type

from sqlalchemy import Computed, FetchedValue, JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, LargeBinary, Numeric, String, Text, Time, UniqueConstraint, text as sql_text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.mysql import BIGINT as MYSQL_BIGINT, INTEGER, MEDIUMBLOB, TINYINT


TABLE_ARGS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_general_ci"}

def _table_args(comment: str) -> dict:
    return {**TABLE_ARGS, "comment": comment}
SOURCE_ID = String(191)


class _UnsignedBoolean(Boolean):
    """MySQL 使用无符号小整数，Python 与 JSON 保留布尔语义。"""


@compiles(_UnsignedBoolean, 'mysql')
def _mysql_unsigned_boolean(element, compiler, **kwargs):
    return 'TINYINT UNSIGNED'


class _UpdateTimestamp(TextClause):
    """MySQL 服务端更新时间语义；SQLite 仅用于既有离线单测建表。"""
    inherit_cache = True


@compiles(_UpdateTimestamp, 'sqlite')
def _sqlite_update_timestamp(element, compiler, **kwargs):
    return 'CURRENT_TIMESTAMP'


class Base(DeclarativeBase):
    pass


class JdAuthorization(Base):
    __tablename__ = 'jd_authorization'
    scope: Mapped[str] = mapped_column(String(64), primary_key=True, comment='应用和商家标识的区分大小写组合摘要')
    appkey: Mapped[str] = mapped_column(String(191), comment='京东应用标识')
    vender_id: Mapped[str] = mapped_column(String(191), comment='京东商家标识')
    created_ms: Mapped[int] = mapped_column(BigInteger, comment='京东签发时间毫秒')
    expires_ms: Mapped[int] = mapped_column(BigInteger, comment='京东授权到期时间毫秒')
    ciphertext: Mapped[str] = mapped_column(Text, comment='当前授权令牌的认证加密密文')
    __table_args__ = _table_args('京东应用商家当前授权')


class JdPushBody(Base):
    __tablename__ = 'jd_push_body'
    request_id: Mapped[str] = mapped_column(String(32), primary_key=True, comment='关联京东推送历史的请求编号')
    received_ms: Mapped[int] = mapped_column(BigInteger, comment='回调接收时间毫秒')
    raw_body: Mapped[bytes] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), 'mysql'), comment='京东 POST 请求体原始字节，含明文凭据')
    __table_args__ = _table_args('京东推送原文，每次请求保存一份')


class JdPushRecord(Base):
    __tablename__ = 'jd_push_record'
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment='推送明细流水号')
    request_id: Mapped[str] = mapped_column(String(32), comment='服务端生成的单次接收编号')
    position: Mapped[int | None] = mapped_column(Integer, comment='推送中从一开始的条目序号，报文错误时为空')
    scope: Mapped[str | None] = mapped_column(String(64), comment='识别到的应用和商家组合摘要')
    appkey: Mapped[str | None] = mapped_column(String(191), comment='识别到的京东应用标识')
    vender_id: Mapped[str | None] = mapped_column(String(191), comment='识别到的京东商家标识')
    created_ms: Mapped[int | None] = mapped_column(BigInteger, comment='京东签发时间毫秒')
    received_ms: Mapped[int] = mapped_column(BigInteger, comment='本次接收时间毫秒')
    result: Mapped[str] = mapped_column(String(24), comment='首次、更新、重复、旧推送、冲突或失败')
    reason: Mapped[str | None] = mapped_column(String(160), comment='脱敏后的处理失败原因')
    __table_args__ = (Index('ix_jd_push_scope_id', 'scope', 'id'), _table_args('京东授权推送处理历史'))


class OAuthState(Base):
    __tablename__ = "oauth_state"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True, comment="OAuth 状态摘要")
    expires_at: Mapped[datetime] = mapped_column(DateTime, comment="OAuth 状态过期时间")
    __table_args__ = _table_args("OAuth 登录状态记录")


class LoginIdentity(Base):
    __tablename__ = "login_identity"
    open_id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="飞书开放标识")
    user_id: Mapped[str] = mapped_column(SOURCE_ID, comment="飞书用户标识")
    tenant_key: Mapped[str] = mapped_column(SOURCE_ID, comment="飞书租户标识")
    __table_args__ = _table_args("飞书登录身份映射")


class WorkerLease(Base):
    __tablename__ = "org_worker_lease"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, comment="worker 租约单例标识")
    owner: Mapped[str | None] = mapped_column(SOURCE_ID, comment="当前 worker 标识")
    generation: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, comment="租约世代号")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, comment="租约过期时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="本地Worker租约记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="本地Worker租约记录最后变更UTC时间")
    __table_args__ = _table_args("同步 Worker 租约")


class PendingFact(Base):
    __tablename__ = 'org_pending_fact'
    object_type: Mapped[str] = mapped_column(String(32),primary_key=True, comment="待核实对象类型")
    source_id: Mapped[str] = mapped_column(SOURCE_ID,primary_key=True, comment="待核实来源标识")
    normalized_data: Mapped[dict] = mapped_column(JSON, comment="待核实规范化数据")
    error_code: Mapped[str] = mapped_column(String(64), comment="待核实错误编码")
    updated_at: Mapped[datetime] = mapped_column(DateTime, comment="待核实记录更新时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="本地待核实事实记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="本地待核实事实记录最后变更UTC时间")
    __table_args__ = _table_args("待核实同步事实")


class DatasetState(Base):
    __tablename__ = "org_dataset_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, comment="数据集状态单例标识")
    dataset_epoch: Mapped[str] = mapped_column(SOURCE_ID, comment="数据集世代标识")
    data_version: Mapped[int] = mapped_column(BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), "mysql"), default=0, comment="已提交数据版本号")
    initialization_status: Mapped[str] = mapped_column(String(32), default="pending", comment="初始化状态")
    coverage_status: Mapped[str] = mapped_column(String(32), default="unknown", comment="通讯录覆盖状态")
    last_full_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="最近一次全量同步时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="本地数据集状态记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="本地数据集状态记录最后变更UTC时间")
    __table_args__ = _table_args("组织数据集状态单例")


class SystemSetting(Base):
    __tablename__ = "system_setting"
    setting_key: Mapped[str] = mapped_column(String(128), primary_key=True, comment="系统设置键名")
    value: Mapped[str] = mapped_column(Text, comment="系统设置值")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="本地系统设置记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="本地系统设置记录最后变更UTC时间")
    __table_args__ = _table_args("系统设置")


class TenantToken(Base):
    __tablename__ = "feishu_tenant_token"
    scope: Mapped[str] = mapped_column(String(64), primary_key=True, comment="环境、应用及租户标识的摘要")
    ciphertext: Mapped[str | None] = mapped_column(Text, comment="租户访问令牌的认证加密密文")
    expires_at: Mapped[int | None] = mapped_column(BigInteger, comment="飞书令牌到期的UTC纪元秒")
    __table_args__ = _table_args("飞书租户令牌跨进程缓存")


class Department(Base):
    __tablename__ = "department"
    id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="内部部门稳定标识")
    feishu_department_id: Mapped[str] = mapped_column(SOURCE_ID, comment="飞书部门标识")
    parent_id: Mapped[str | None] = mapped_column(SOURCE_ID, ForeignKey("department.id"), comment="父部门标识")
    name: Mapped[str] = mapped_column(String(255), comment="部门名称")
    sort_order: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), default=0, server_default='0', comment="同父级共享的本地展示顺序，非负整数，普通同步保留")
    leader_user_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="部门负责人用户标识")
    leaders: Mapped[list | None] = mapped_column(JSON(none_as_null=True), comment="完整负责人及主副身份；空数组表示未设置，空值表示待同步")
    chat_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="部门群标识；空字符串表示未绑定，空值表示待同步")
    status: Mapped[str] = mapped_column(String(32), default="active", comment="部门状态")
    sync_quality: Mapped[str] = mapped_column(String(32), default="unknown", comment="部门资料核验状态，用于同步监控和员工门店归属计算")
    is_root: Mapped[bool] = mapped_column(_UnsignedBoolean, default=False, comment="是否为组织树唯一根节点，部门ID为0")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="最近一次由同步流程写入或确认的UTC时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment="本地部门记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment="本地部门记录最后变更UTC时间")
    __table_args__ = (
        UniqueConstraint('feishu_department_id', name='uk_feishu_department_id'),
        Index('idx_department_order', 'parent_id', 'sort_order', 'id'),
        Index('idx_parent_id', 'parent_id'),
        _table_args("飞书部门目录"),
    )


class Employee(Base):
    __tablename__ = "employee"
    id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="内部员工稳定标识")
    feishu_user_id: Mapped[str] = mapped_column(SOURCE_ID, comment="飞书用户标识")
    open_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="飞书用户开放标识")
    name: Mapped[str] = mapped_column(String(255), comment="员工姓名")
    employee_no: Mapped[str | None] = mapped_column(String(128), comment="员工工号")
    seat_names: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), comment="飞书用户席位名称列表，空数组表示未分配，空值表示未采集或不可读")
    mobile: Mapped[str | None] = mapped_column(String(128), comment="飞书完整手机号，空值含义由字段可读性说明")
    email: Mapped[str | None] = mapped_column(String(254), comment="飞书人员邮箱，缺省或不可读时为空，可读性记录于 field_readability")
    avatar_url: Mapped[str | None] = mapped_column(String(2048), comment="飞书人员头像 HTTPS 地址，缺省或不可读时为空")
    join_time: Mapped[int | None] = mapped_column(BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), 'mysql'), comment="飞书入职时间 Unix 秒时间戳，按北京时间展示日期，未填写或不可读时为空")
    is_frozen: Mapped[bool | None] = mapped_column(_UnsignedBoolean, comment="飞书账号是否暂停，NULL 表示未知")
    is_resigned: Mapped[bool | None] = mapped_column(_UnsignedBoolean, comment="飞书账号是否离职，NULL 表示未知")
    is_activated: Mapped[bool | None] = mapped_column(_UnsignedBoolean, comment="飞书账号是否已激活，NULL 表示未知")
    is_exited: Mapped[bool | None] = mapped_column(_UnsignedBoolean, comment="飞书账号是否主动退出，NULL 表示未知")
    is_unjoin: Mapped[bool | None] = mapped_column(_UnsignedBoolean, comment="飞书账号是否未加入，NULL 表示未知")
    field_readability: Mapped[dict | None] = mapped_column(JSON, comment="手机号、邮箱、头像、入职时间及账号标志的可读性：readable、not_collected、unreadable")
    employee_type_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="员工类型枚举选项标识")
    employee_type_name: Mapped[str | None] = mapped_column(String(255), comment="员工类型展示名称")
    job_title: Mapped[str | None] = mapped_column(String(255), comment="员工职务")
    leader_user_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="直属上级用户标识")
    permission_role_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="权限角色选项标识")
    permission_role_name: Mapped[str | None] = mapped_column(String(255), comment="权限角色展示名称")
    store_attribute_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="门店属性选项标识")
    store_attribute_name: Mapped[str | None] = mapped_column(String(255), comment="门店属性展示名称")
    status: Mapped[str] = mapped_column(String(32), default="active", comment="员工状态")
    sync_quality: Mapped[str] = mapped_column(String(32), default="unknown", comment="员工同步质量")
    primary_department_id: Mapped[str | None] = mapped_column(SOURCE_ID, ForeignKey("department.id"), comment="主部门标识")
    primary_store_status: Mapped[str] = mapped_column(String(32), default="unknown", comment="主门店解析状态")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="最近一次由同步流程写入或确认的UTC时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment="本地员工记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment="本地员工记录最后变更UTC时间")
    __table_args__ = (
        UniqueConstraint('feishu_user_id', name='uk_feishu_user_id'),
        UniqueConstraint('open_id', name='uk_open_id'),
        Index('idx_primary_department_id', 'primary_department_id'),
        _table_args("飞书员工目录"),
    )


class EmployeeDepartureSnapshot(Base):
    __tablename__ = "employee_departure_snapshot"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment="离职任职快照自增标识")
    employee_id: Mapped[str] = mapped_column(String(191), comment="离职员工稳定标识")
    publication_id: Mapped[str] = mapped_column(String(32), comment="本次任职结束的组织同步事务标识")
    detected_at: Mapped[datetime] = mapped_column(DateTime, comment="同步检测到任职结束的UTC时间，非人事离职日期")
    source: Mapped[str] = mapped_column(String(16), comment="任职信息来源：publication 同步留存，history 变更日志还原")
    job_id: Mapped[str | None] = mapped_column(String(191), comment="关联的同步任务标识，事件直接发布时可为空")
    event_id: Mapped[str | None] = mapped_column(String(191), comment="关联的飞书事件标识，非事件同步时为空")
    primary_department_id: Mapped[str | None] = mapped_column(String(191), comment="离职前主部门标识，无法确认时为空")
    departments: Mapped[list] = mapped_column(JSON, comment="离职前有效部门的标识、名称和当时的路径，空数组表示无可用记录")
    job_title: Mapped[str | None] = mapped_column(String(255), comment="离职前最后记录的职务，未设置或无法确认时为空")
    profile: Mapped[dict] = mapped_column(JSON, comment="离职前直属上级、成员类型、门店属性和权限角色的标识和展示名称，仅供历史展示")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment="快照创建UTC时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment="快照最后更新UTC时间")
    __table_args__ = (
        UniqueConstraint("employee_id", "publication_id", name="uk_employee_id_publication_id"),
        Index("idx_employee_id_id", "employee_id", "id"),
        _table_args("员工离职前任职快照，仅供管理员查阅"),
    )


class EmployeeDepartment(Base):
    __tablename__ = "employee_department"
    employee_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("employee.id"), primary_key=True, comment="员工标识")
    department_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("department.id"), primary_key=True, comment="部门标识")
    is_primary: Mapped[bool] = mapped_column(_UnsignedBoolean, default=False, comment="是否为主部门关系")
    is_active: Mapped[bool] = mapped_column(_UnsignedBoolean, default=True, comment="关系是否有效")
    __table_args__ = (Index('idx_department_id', 'department_id'), _table_args("员工部门关系"))


class StoreProfile(Base):
    __tablename__ = "store_profile"
    department_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("department.id"), primary_key=True, comment="门店对应部门标识")
    is_store: Mapped[bool] = mapped_column(Boolean, default=False, comment="是否标记为门店")
    store_code: Mapped[str | None] = mapped_column(String(128), unique=True, comment="门店编码")
    notes: Mapped[str | None] = mapped_column(Text, comment="门店备注")
    __table_args__ = _table_args("门店资料")


class StoreCodeReservation(Base):
    __tablename__ = "store_code_reservation"
    store_code: Mapped[str] = mapped_column(String(128), primary_key=True, comment="预留门店编码")
    department_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("department.id"), comment="占用该编码的部门标识")
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="编码预留时间")
    __table_args__ = _table_args("门店编码预留")


class EmployeeStore(Base):
    __tablename__ = "employee_store"
    employee_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("employee.id"), primary_key=True, comment="员工标识")
    store_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("department.id"), primary_key=True, comment="门店部门标识")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, comment="是否为主门店关系")
    path: Mapped[list] = mapped_column(JSON, comment="门店路径标识列表")
    __table_args__ = _table_args("员工门店关系")


class FeishuConnection(Base):
    __tablename__ = "feishu_connection"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, comment="飞书连接单例标识")
    tenant_key: Mapped[str | None] = mapped_column(SOURCE_ID, unique=True, comment="飞书租户标识")
    app_id: Mapped[str] = mapped_column(SOURCE_ID, comment="飞书应用标识")
    status: Mapped[str] = mapped_column(String(32), comment="连接状态")
    custom_attrs: Mapped[dict] = mapped_column(JSON, default=dict, server_default=sql_text("('{}')"), comment="自定义字段映射与选项定义")
    __table_args__ = _table_args("飞书连接配置")


class AdminAllowlist(Base):
    __tablename__ = "admin_allowlist"
    open_id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="管理员飞书开放标识")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="加入白名单时间")
    __table_args__ = _table_args("管理员白名单")


class AdminSession(Base):
    __tablename__ = "admin_session"
    id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="管理员会话内部标识")
    token_digest: Mapped[str] = mapped_column(String(64), comment="管理员会话令牌 SHA-256 摘要")
    open_id: Mapped[str] = mapped_column(SOURCE_ID, index=True, comment="管理员飞书开放标识")
    csrf_hash: Mapped[str] = mapped_column(String(64), comment="CSRF 令牌摘要")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="会话过期时间")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="会话撤销时间")
    __table_args__ = (UniqueConstraint("token_digest", name="uq_admin_session_token_digest"), _table_args("管理员登录会话"))


class ApiClient(Base):
    __tablename__ = "api_client"
    id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="API 客户端标识")
    name: Mapped[str] = mapped_column(String(255), comment="API 客户端名称")
    secret_hash: Mapped[str] = mapped_column(String(255), comment="客户端密钥摘要")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="创建时间")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="撤销时间")
    __table_args__ = _table_args("只读 API 客户端")


class SyncJob(Base):
    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "org_sync_job"
    id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="同步任务标识")
    type: Mapped[str] = mapped_column(String(32), comment="同步任务类型")
    name: Mapped[str | None] = mapped_column(String(255), comment="同步任务名称")
    trigger_source: Mapped[str | None] = mapped_column(String(32), comment="任务触发来源")
    description: Mapped[str | None] = mapped_column(Text, comment="同步任务说明")
    root_department_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="子树同步根部门标识")
    requested_by: Mapped[str] = mapped_column(String(255), comment="任务请求方")
    status: Mapped[str] = mapped_column(String(32), comment="任务状态")
    phase: Mapped[str | None] = mapped_column(String(64), comment="任务阶段")
    attempt: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=1, comment="任务尝试次数")
    execution_count: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, server_default=sql_text("0"), comment="任务执行次数")
    retry_count: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, server_default=sql_text("0"), comment="任务重试次数")
    result_revision: Mapped[int] = mapped_column(
        BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), "mysql"),
        default=0, server_default=sql_text("0"), comment="任务已提交的结果发布批次版本，每次发布事务递增")
    total_count: Mapped[int | None] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), comment="任务对象总数")
    success_count: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, server_default=sql_text("0"), comment="任务成功对象数")
    failure_count: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, server_default=sql_text("0"), comment="任务失败对象数")
    lease_generation: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=0, comment="任务租约世代号")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="任务租约过期时间")
    error_code: Mapped[str | None] = mapped_column(String(64), comment="任务错误编码")
    error_detail: Mapped[str | None] = mapped_column(Text, comment="任务错误详情")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="任务创建时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), server_onupdate=FetchedValue(), comment="任务更新时间")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="任务开始时间")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="任务结束时间")
    active_root_kind: Mapped[int | None] = mapped_column(Integer().with_variant(TINYINT(unsigned=True), "mysql"), Computed("CASE WHEN status IN ('queued','running') THEN CASE WHEN root_department_id IS NULL THEN 0 ELSE 1 END ELSE NULL END", persisted=True), comment="活动任务根范围类型，0为全量，1为指定根，非活动任务为空")
    active_root_id: Mapped[str | None] = mapped_column(SOURCE_ID, Computed("COALESCE(root_department_id, '')", persisted=True), nullable=True, comment="活动任务根范围标识，空根转换为空字符串")
    __table_args__ = (
        Index("ix_sync_job_scope", "type", "root_department_id", "status"),
        Index("idx_sync_job_create_time", "create_time", "id"),
        Index("idx_sync_job_status_create_time", "status", "create_time", "id"),
        UniqueConstraint("type", "active_root_kind", "active_root_id", name="uk_sync_job_active_scope"),
        _table_args("同步任务"),
    )


class SyncJobDetail(Base):
    __tablename__ = "org_sync_job_detail"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="任务明细自增标识")
    job_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("org_sync_job.id"), comment="所属同步任务标识")
    object_type: Mapped[str] = mapped_column(String(32), comment="任务对象类型")
    object_id: Mapped[str] = mapped_column(SOURCE_ID, comment="任务对象标识")
    object_name: Mapped[str | None] = mapped_column(String(255), comment="任务对象名称快照")
    status: Mapped[str] = mapped_column(String(32), comment="对象处理状态")
    error_code: Mapped[str | None] = mapped_column(String(64), comment="对象错误编码")
    error_message: Mapped[str | None] = mapped_column(Text, comment="对象错误摘要")
    attempt: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), default=1, comment="对象处理尝试次数")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="对象处理开始时间")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="对象处理结束时间")
    change_log_id: Mapped[int | None] = mapped_column(BigInteger, comment="关联变更日志标识")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="本地同步任务明细记录创建UTC时间，存量以迁移时刻为起点")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="本地同步任务明细记录最后变更UTC时间")
    __table_args__ = (Index("ix_sync_job_detail_job_id", "job_id"), UniqueConstraint("job_id", "object_type", "object_id", name="uq_sync_job_detail_object"), _table_args("同步任务明细"))


class EventInbox(Base):
    __tablename__ = "event_inbox"
    event_id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="飞书事件标识")
    event_type: Mapped[str] = mapped_column(String(128), comment="飞书事件类型")
    object_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="事件对象标识")
    payload: Mapped[dict] = mapped_column(JSON, comment="事件原始载荷")
    status: Mapped[str] = mapped_column(String(32), index=True, comment="事件处理状态")
    attempts: Mapped[int] = mapped_column(Integer, default=0, comment="事件处理尝试次数")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="事件接收时间")
    __table_args__ = _table_args("飞书事件收件箱")


class SyncStaging(Base):
    __tablename__ = "org_sync_staging"
    job_id: Mapped[str] = mapped_column(SOURCE_ID, ForeignKey("org_sync_job.id"), primary_key=True, comment="所属同步任务标识")
    object_type: Mapped[str] = mapped_column(String(32), primary_key=True, comment="暂存对象类型")
    source_id: Mapped[str] = mapped_column(SOURCE_ID, primary_key=True, comment="来源对象标识")
    normalized_data: Mapped[dict] = mapped_column(JSON, comment="规范化对象数据")
    __table_args__ = _table_args("同步暂存数据")


class ChangeLog(Base):
    __tablename__ = "change_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="变更日志自增标识")
    object_type: Mapped[str] = mapped_column(String(32), comment="变更对象类型")
    object_id: Mapped[str] = mapped_column(SOURCE_ID, comment="变更对象标识")
    source: Mapped[str] = mapped_column(String(32), comment="变更来源")
    actor: Mapped[str | None] = mapped_column(String(255), comment="操作主体")
    job_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="关联同步任务标识")
    publication_id: Mapped[str | None] = mapped_column(String(32), comment="组织同步事务发布标识，用于合并同一对象的变更")
    event_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="组织变更关联的飞书订阅事件标识")
    sync_source: Mapped[str | None] = mapped_column(String(32), comment="组织变更来源：initialize、full、subtree、reconcile 或 event")
    object_name: Mapped[str | None] = mapped_column(String(255), comment="组织对象变更时的名称快照")
    executor_name: Mapped[str | None] = mapped_column(String(255), comment="组织变更执行人名称快照")
    before_data: Mapped[dict | None] = mapped_column(JSON, comment="变更前数据")
    after_data: Mapped[dict | None] = mapped_column(JSON, comment="变更后数据")
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, comment="变更提交时间")
    __table_args__ = (Index("ix_change_log_job_committed", "job_id", "committed_at", "id"),
                      _table_args("数据变更审计日志"))


class WechatMiniProgram(Base):
    __tablename__ = "wechat_miniprogram"
    appid: Mapped[str] = mapped_column(String(32), primary_key=True, comment="微信小程序 AppID")
    name: Mapped[str] = mapped_column(String(120), comment="管理页面显示的小程序名称")
    token_mode: Mapped[str] = mapped_column(String(12), comment="凭据获取方式 url 或 secret")
    credential_ciphertext: Mapped[str] = mapped_column(Text, comment="加密后的凭据来源配置")
    is_orders_enabled: Mapped[bool] = mapped_column(_UnsignedBoolean, server_default="0", comment="是否查询待发货订单")
    shipping_time: Mapped[time_type | None] = mapped_column(Time, comment="北京时间每日上报时刻，空表示暂停自动上报")
    item_description: Mapped[str | None] = mapped_column(String(120), comment="自动上报使用的商品描述")
    schedule_updated_at: Mapped[datetime] = mapped_column(DateTime, comment="当前上报计划开始生效的 UTC 时间")
    quick_threshold: Mapped[int | None] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), comment="快速验证余量提醒阈值，空表示关闭")
    real_time_threshold: Mapped[int | None] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), comment="实时验证余量提醒阈值，空表示关闭")
    quota_alerts: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="各组件当前低余量事件的标识、首次余量及投递状态")
    quota_check_at: Mapped[datetime | None] = mapped_column(DateTime, comment="下次允许检查组件余量的 UTC 时间，空表示立即检查")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="小程序登记记录创建 UTC 时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="小程序登记记录最后修改 UTC 时间")
    __table_args__ = (
        Index("idx_wx_app_name", "name", "appid"),
        Index("idx_wx_app_schedule", "is_orders_enabled", "shipping_time", "appid"),
        _table_args("微信小程序登记。AppID 是微信外部稳定标识，作为自然主键保留")
    )

    @property
    def orders_enabled(self) -> bool:
        """兼容旧内部调用，数据库列遵循 is_xxx 命名。"""
        return self.is_orders_enabled

    @orders_enabled.setter
    def orders_enabled(self, value: bool) -> None:
        self.is_orders_enabled = value


class WechatShippingRun(Base):
    __tablename__ = "wechat_shipping_run"
    appid: Mapped[str] = mapped_column(String(32), primary_key=True, comment="执行任务的小程序 AppID")
    business_date: Mapped[date] = mapped_column(Date, primary_key=True, comment="计划所属北京时间日期")
    started_at: Mapped[datetime] = mapped_column(DateTime, comment="任务开始的 UTC 时间")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment="任务结束的 UTC 时间")
    status: Mapped[str] = mapped_column(String(24), comment="执行状态 running、succeeded、partial、failed 或 interrupted")
    inputs: Mapped[dict] = mapped_column(JSON, comment="本次任务实际使用的无凭据配置")
    processed: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), server_default="0", comment="已经开始处理的订单数")
    succeeded: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), server_default="0", comment="已确认上报成功数")
    failed: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), server_default="0", comment="已确认上报失败数")
    unconfirmed: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), server_default="0", comment="上报结果待核实数，含尚在请求中的订单")
    notify_at: Mapped[datetime | None] = mapped_column(DateTime, comment="下次投递发货汇总的 UTC 时间，空表示无需投递")
    retry_at: Mapped[datetime | None] = mapped_column(DateTime, comment="下次自动重试或人工补发的 UTC 时间，空表示未排队")
    executions: Mapped[list | None] = mapped_column(JSON(none_as_null=True), comment="发货各轮触发方式、时间、脱敏结果及失败原因，空表示旧任务")
    error_code: Mapped[str | None] = mapped_column(String(64), comment="任务级失败或中断代码")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="订单上报任务记录创建 UTC 时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="订单上报任务记录最后修改 UTC 时间")
    __table_args__ = (
        Index("idx_wx_run_app_start", "appid", "started_at", "business_date"),
        Index("idx_wx_run_app_finish", "appid", "finished_at", "business_date"),
        Index("idx_wx_run_status", "appid", "status", "business_date"),
        Index("idx_wx_run_notify", "notify_at", "appid"),
        Index("idx_wx_run_retry", "retry_at", "appid"),
        _table_args("微信小程序订单上报任务执行记录。AppID 和业务日期组成计划自然主键")
    )


class WechatShippingAttempt(Base):
    __tablename__ = "wechat_shipping_attempt"
    appid: Mapped[str] = mapped_column(String(32), primary_key=True, comment="关联任务的小程序 AppID")
    business_date: Mapped[date] = mapped_column(Date, primary_key=True, comment="关联任务的北京时间日期")
    transaction_id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="用于防重和回查的微信支付单号")
    status: Mapped[str] = mapped_column(String(16), comment="订单上报结果 succeeded、failed 或 unconfirmed")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="订单上报尝试记录创建 UTC 时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="订单上报尝试记录最后修改 UTC 时间")
    __table_args__ = (
        Index("idx_wx_attempt_status", "appid", "business_date", "status", "transaction_id"),
        _table_args("微信小程序逐单上报回查凭据。AppID、业务日期和支付单号组成防重自然主键"),
    )


class WechatApiCall(Base):
    __tablename__ = "wechat_api_call"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="微信小程序管理接口调用审计事件标识")
    request_id: Mapped[str] = mapped_column(String(36), comment="本次管理请求关联标识")
    appid: Mapped[str | None] = mapped_column(String(32), comment="调用涉及的小程序 AppID")
    actor_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment="已认证管理员开放标识")
    action: Mapped[str] = mapped_column(String(64), comment="登记的管理接口动作")
    method: Mapped[str] = mapped_column(String(16), comment="实际 HTTP 方法")
    route: Mapped[str] = mapped_column(String(255), comment="接口路由模板")
    status_code: Mapped[int | None] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), "mysql"), comment="已观察到的最终 HTTP 状态码")
    outcome: Mapped[str] = mapped_column(String(24), comment="调用结果 responded、failed 或 aborted")
    started_at: Mapped[datetime] = mapped_column(DateTime, comment="请求开始 UTC 时间")
    finished_at: Mapped[datetime] = mapped_column(DateTime, comment="请求结束 UTC 时间")
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text("CURRENT_TIMESTAMP"), comment="管理接口审计记录创建 UTC 时间")
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="管理接口审计记录最后修改 UTC 时间")
    __table_args__ = (
        Index("idx_wx_api_request", "request_id"),
        Index("idx_wx_api_app_start", "appid", "started_at"),
        _table_args("微信小程序管理接口调用审计。UUID 是服务端生成的审计事件标识")
    )


class OperationReceipt(Base):
    """Agent 能力调用的一次操作回执。"""

    __tablename__ = "operation_receipt"
    operation_id: Mapped[str] = mapped_column(
        SOURCE_ID, primary_key=True, comment="Agent 能力调用的一次操作稳定标识"
    )
    idempotency_key: Mapped[str] = mapped_column(
        SOURCE_ID, nullable=False, comment="用于防止重复提交的幂等键"
    )
    capability: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="被调用的能力名称"
    )
    actor_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="调用主体类型，例如人工、Agent 或 CI"
    )
    actor_id: Mapped[str] = mapped_column(
        SOURCE_ID, nullable=False, comment="调用主体的稳定身份标识"
    )
    environment: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="操作运行环境，例如 production 或 test"
    )
    run_id: Mapped[str | None] = mapped_column(
        SOURCE_ID, comment="关联的 Agent 运行标识"
    )
    case_id: Mapped[str | None] = mapped_column(
        SOURCE_ID, comment="关联的 Evaluation 用例标识"
    )
    request_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="规范化请求内容的摘要"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="操作回执状态"
    )
    job_id: Mapped[str | None] = mapped_column(
        SOURCE_ID, comment="关联的同步任务标识"
    )
    before_epoch: Mapped[str] = mapped_column(
        SOURCE_ID, nullable=False, comment="请求开始时的数据集世代标识"
    )
    before_version: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="请求开始时的数据版本号"
    )
    committed_epoch: Mapped[str | None] = mapped_column(
        SOURCE_ID, comment="业务提交后的数据集世代标识"
    )
    committed_version: Mapped[int | None] = mapped_column(
        BigInteger, comment="业务提交后的数据版本号"
    )
    result_summary: Mapped[dict | None] = mapped_column(
        JSON, comment="脱敏后的结构化结果摘要"
    )
    error_code: Mapped[str | None] = mapped_column(
        String(64), comment="最近一次失败的稳定错误编码"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="操作回执创建时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="操作回执最近更新时间"
    )
    __table_args__ = (
        UniqueConstraint(
            "actor_id", "environment", "idempotency_key", name="uq_operation_receipt_idempotency"
        ),
        Index("ix_operation_receipt_capability", "capability"),
        Index("ix_operation_receipt_actor_id", "actor_id"),
        Index("ix_operation_receipt_environment", "environment"),
        Index("ix_operation_receipt_run_id", "run_id"),
        Index("ix_operation_receipt_case_id", "case_id"),
        Index("ix_operation_receipt_status", "status"),
        Index("ix_operation_receipt_job_id", "job_id"),
        Index("ix_operation_receipt_error_code", "error_code"),
        Index("ix_operation_receipt_created_at", "created_at"),
        _table_args("Agent 操作回执记录"),
    )


class TencentAccount(Base):
    __tablename__ = 'tencent_account'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='腾讯云账号内部标识')
    uin: Mapped[str] = mapped_column(SOURCE_ID, nullable=False, comment='不可重新绑定的腾讯云主账号 UIN 字符串')
    alias: Mapped[str] = mapped_column(String(128), nullable=False, comment='管理员维护的中文账号别名')
    credential_ref: Mapped[str] = mapped_column(String(64), nullable=False, comment='后端受控凭据注册表引用，不保存可用密钥')
    credential_ciphertext: Mapped[str | None] = mapped_column(Text, comment='独立密钥加密的腾讯云凭据对')
    secret_id_masked: Mapped[str | None] = mapped_column(String(12), comment='腾讯云密钥编号的前后四位脱敏展示值')
    secret_key_masked: Mapped[str | None] = mapped_column(String(12), comment='腾讯云密钥的前后四位脱敏展示值')
    revision: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), default=1, server_default='1', comment='账号维护并发修订号，每次有效维护递增')
    credential_revision: Mapped[int] = mapped_column(Integer, default=1, server_default='1', comment='账号安全修订号，凭据轮换或启停后隔离旧在途结果')
    is_enabled: Mapped[bool] = mapped_column(Boolean().with_variant(TINYINT(unsigned=True), 'mysql'), default=True, server_default='1', comment='账号总开关：1启用，0停用并禁止新结果')
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, comment='归属验证状态，仅 verified 可执行查询')
    verified_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment='最近一次实际归属验证成功的 UTC 时间')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='账号登记 UTC 时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='账号最后修改 UTC 时间')
    __table_args__ = (UniqueConstraint('uin', name='uk_tencent_account_uin'), _table_args('独立腾讯云账号及受控凭据绑定'))


class TencentApiCall(Base):
    __tablename__ = 'tencent_api_call'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment='每次实际调用的唯一审计事件标识')
    request_id: Mapped[str] = mapped_column(String(36), comment='服务端生成的本次入站请求关联标识')
    direction: Mapped[str] = mapped_column(String(16), comment='调用方向：inbound入站，outbound腾讯云出站')
    action: Mapped[str] = mapped_column(String(64), comment='服务端登记的业务动作，未知为 unknown')
    permission_code: Mapped[str | None] = mapped_column(String(64), comment='本次服务端实际执行的独立权限动作')
    actor_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment='已认证管理员开放标识，匿名拒绝为空')
    target_id: Mapped[str | None] = mapped_column(SOURCE_ID, comment='必要的账号 UIN 或外部操作目标，不保存财务正文')
    method: Mapped[str] = mapped_column(String(16), comment='实际 HTTP 方法或 SDK 调用方式')
    route: Mapped[str] = mapped_column(String(255), comment='规范接口模板或腾讯云官方动作名称')
    status_code: Mapped[int | None] = mapped_column(Integer, comment='已观察到的 HTTP 状态码，未返回时为空')
    outcome: Mapped[str] = mapped_column(String(32), comment='调用结果：running、succeeded、failed、unknown')
    reason_code: Mapped[str | None] = mapped_column(String(64), comment='稳定错误码，不保存外部异常原文')
    upstream_request_id: Mapped[str | None] = mapped_column(String(128), comment='腾讯云返回的请求标识，不保存余额或账单')
    started_at: Mapped[datetime] = mapped_column(DateTime, comment='实际调用开始 UTC 时间')
    returned_at: Mapped[datetime | None] = mapped_column(DateTime, comment='观察到实际响应返回的 UTC 时间，未观测为空')
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment='调用结束 UTC 时间，未结束为空')
    duration_ms: Mapped[int | None] = mapped_column(Integer, comment='单调时钟测量的实际耗时毫秒数')
    __table_args__ = (
        Index('idx_tencent_api_call_request_id', 'request_id'),
        Index('idx_tencent_api_call_rate_window', 'direction', 'action', 'target_id', 'started_at'),
        _table_args('腾讯云模块实际请求事实，元信息白名单且不保存财务正文'),
    )


class TencentSyncConfig(Base):
    __tablename__ = 'tencent_sync_config'
    reconcile_day: Mapped[int] = mapped_column(Integer, default=3, server_default='3', comment='上月费用核对日，3至31，短月取月末')
    next_collection_at: Mapped[datetime | None] = mapped_column(DateTime, comment='尚未处理的下一自动计划时刻，UTC')
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='腾讯云业务配置标识')
    account_id: Mapped[int] = mapped_column(Integer, comment='所属腾讯云账号标识')
    business: Mapped[str] = mapped_column(String(32), default='cost', comment='业务类型，cost表示成本')
    is_enabled: Mapped[bool] = mapped_column(Boolean().with_variant(TINYINT(unsigned=True), 'mysql'), default=False, server_default='0', comment='成本能力开关，默认关闭')
    revision: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), default=1, server_default='1', comment='配置并发修订号，普通编辑仅影响新轮次')
    control_revision: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), default=1, server_default='1', comment='启停控制修订号，隔离停用前旧任务')
    run_policy: Mapped[dict | None] = mapped_column(JSON, comment='经过校验的重试预算、租约心跳及排队策略')
    frequency: Mapped[str] = mapped_column(String(32), default='manual', comment='执行频率：manual手动、monthly每月三日、daily每日或weekly每周日')
    execution_time: Mapped[str] = mapped_column(String(5), default='13:30', server_default='13:30', comment='自动计划的北京时间时分，默认建议13:30可修改')
    history_progress: Mapped[dict | None] = mapped_column(JSON, comment='经类型校验的历史发现检查点，来源窗口不代表账号历史起点')
    schedule_start_date: Mapped[date | None] = mapped_column(Date, comment='首次日周计划的补漏日期锚点，不代表已核验历史起点')
    schedule_start_month: Mapped[str | None] = mapped_column(String(7), comment='首次启用月模式时的补漏起点，不代表已核验历史起点')
    currency: Mapped[str] = mapped_column(String(3), default='CNY', comment='境内账单声明币种，不由源接口返回')
    owner: Mapped[str | None] = mapped_column(String(36), comment='本配置当前执行者标识')
    generation: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), default=0, server_default='0', comment='配置执行资格递增代次')
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, comment='执行资格到期UTC时刻')
    active_job_id: Mapped[int | None] = mapped_column(Integer, comment='本配置正在执行的任务标识')
    last_success_month: Mapped[str | None] = mapped_column(String(7), comment='最近一次完整提交的账月')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='配置创建UTC时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='配置更新UTC时间')
    __table_args__ = (UniqueConstraint('account_id', 'business', name='uk_tencent_config_business'), _table_args('腾讯云账号按业务独立配置及执行互斥'))


class TencentSyncJob(Base):
    __tablename__ = 'tencent_sync_job'
    task_type: Mapped[str | None] = mapped_column(String(12), comment='采集类型：daily每日、monthly每月核对、manual手工')
    predecessor_id: Mapped[int | None] = mapped_column(Integer, comment='开始前必须结束的每日采集或前一手工账月任务')
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='一次逻辑成本任务标识')
    config_id: Mapped[int] = mapped_column(Integer, comment='所属业务配置标识')
    account_id: Mapped[int] = mapped_column(Integer, comment='所属腾讯云账号标识')
    dataset_epoch: Mapped[str] = mapped_column(SOURCE_ID, comment='受理时冻结的初始化世代，用于隔离幂等键')
    idempotency_key: Mapped[str] = mapped_column(String(128), comment='配置内可靠请求幂等键')
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default='0', comment='实际领取优先级：0近期或人工，20历史发现；活动重试保持资格')
    kind: Mapped[str] = mapped_column(String(16), default='period', server_default='period', comment='任务种类：batch纯汇总父批次或period实际期间')
    parent_job_id: Mapped[int | None] = mapped_column(Integer, comment='期间所属父批次标识，独立手动期间为空')
    month: Mapped[str | None] = mapped_column(String(7), comment='实际日月期间所属自然月YYYY-MM，纯汇总父批次为空')
    status: Mapped[str] = mapped_column(String(32), comment='任务状态pending、running、retry_wait、succeeded或failed')
    snapshot: Mapped[dict] = mapped_column(JSON, comment='冻结配置、口径、范围、可信发起身份及初始化世代，不含秘密')
    request_id: Mapped[str] = mapped_column(String(36), comment='受理请求的服务端关联标识')
    error_code: Mapped[str | None] = mapped_column(String(64), comment='最终稳定失败编码')
    source_job_id: Mapped[int | None] = mapped_column(Integer, comment='人工重跑关联的原逻辑任务，首次采集为空')
    commit_receipt: Mapped[dict | None] = mapped_column(JSON, comment='与费用同事务保存的原始提交回执，用于归档恢复')
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, comment='等待重试最早可领取UTC时刻')
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime, comment='首次领取后执行与重试共同截止UTC时刻')
    queue_deadline_at: Mapped[datetime | None] = mapped_column(DateTime, comment='受理后首次领取排队截止UTC时刻')
    started_at: Mapped[datetime | None] = mapped_column(DateTime, comment='首次实际执行UTC时刻')
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment='任务终结UTC时刻')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='任务可靠受理UTC时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='任务状态更新UTC时间')
    __table_args__ = (
        UniqueConstraint('config_id','dataset_epoch','kind','idempotency_key',name='uk_tencent_job_request'),
        Index('idx_tencent_job_claim','status','config_id','id'),
        Index('idx_tencent_job_priority','config_id','status','priority','id'),
        Index('idx_tencent_sync_job_parent_job_id','parent_job_id'),
        _table_args('腾讯云单月逻辑执行任务，不依赖浏览器会话存活'),
    )


class TencentSyncAttempt(Base):
    __tablename__ = 'tencent_sync_attempt'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='一次真实执行尝试标识')
    job_id: Mapped[int] = mapped_column(Integer, comment='所属逻辑任务标识')
    attempt_no: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), comment='任务内实际尝试序号，从1开始')
    generation: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), comment='领取时的配置执行资格代次')
    owner: Mapped[str] = mapped_column(String(36), comment='本次执行者标识')
    status: Mapped[str] = mapped_column(String(32), comment='尝试状态running、succeeded、failed或unknown')
    execution_input: Mapped[dict] = mapped_column(JSON, comment='执行前可靠保存的完整脱敏实际入参')
    execution_output: Mapped[dict | None] = mapped_column(JSON, comment='处理器实际返回的原子提交回执，不保存账单原文')
    return_state: Mapped[str] = mapped_column(String(32), default='UNKNOWN', server_default='UNKNOWN', comment='实际返回形态VALUE、NOT_RETURNED或UNKNOWN')
    request_id: Mapped[str | None] = mapped_column(String(36), comment='本尝试独立请求关联标识，历史未采集时为空')
    failure_evidence: Mapped[dict | None] = mapped_column(JSON, comment='稳定失败分类与已核实上游请求标识，不保存报文')
    error_code: Mapped[str | None] = mapped_column(String(64), comment='明确失败或未知的稳定原因编码')
    started_at: Mapped[datetime] = mapped_column(DateTime, comment='尝试开始UTC时刻')
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment='尝试终结UTC时刻')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='尝试事实创建UTC时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='尝试事实更新UTC时间')
    __table_args__ = (UniqueConstraint('job_id','attempt_no',name='uk_tencent_attempt_number'), _table_args('腾讯云真实尝试事实，失败记录独立于费用回滚'))


class TencentCostPeriod(Base):
    __tablename__ = 'tencent_cost_period'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='当前完整费用期间标识')
    account_id: Mapped[int] = mapped_column(Integer, comment='所属腾讯云账号标识')
    month: Mapped[str] = mapped_column(String(7), comment='Asia/Shanghai费用所属自然月YYYY-MM')
    granularity: Mapped[str] = mapped_column(String(8), default='month', server_default='month', comment='来源真实粒度day单日或month完整月')
    period_key: Mapped[str] = mapped_column(String(10), default=lambda context: context.get_current_parameters()['month'], comment='原始期间身份：月YYYY-MM或日YYYY-MM-DD')
    currency: Mapped[str] = mapped_column(String(3), comment='独立金额维度的账单声明币种')
    total: Mapped[object] = mapped_column(Numeric(24,8), comment='费用账单总费用，保留8位小数及负退款')
    coverage: Mapped[dict] = mapped_column(JSON, comment='完整边界、费用口径及零值和完整性证明摘要')
    latest_job_id: Mapped[int] = mapped_column(Integer, comment='最近成功提交本期间的任务标识')
    latest_attempt_id: Mapped[int] = mapped_column(Integer, comment='最近成功提交本期间的尝试标识')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='期间首次创建UTC时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='完整期间最后替换UTC时间')
    __table_args__ = (UniqueConstraint('account_id','period_key','currency',name='uk_tencent_period_scope'), Index('idx_tencent_period_month','account_id','currency','month'), _table_args('腾讯云原始日月费用及一致覆盖回执'))


class TencentCostItem(Base):
    __tablename__ = 'tencent_cost_item'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='期间内费用产品行标识，不假设跨期稳定')
    period_id: Mapped[int] = mapped_column(Integer, comment='所属完整费用期间标识')
    row_no: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), comment='本次全量结果内产品行序号')
    business_code: Mapped[str | None] = mapped_column(String(191), comment='可靠映射的产品BusinessCode，不是子产品ProductCode')
    source_name: Mapped[str] = mapped_column(String(255), comment='源接口原始产品显示名称')
    mapping_status: Mapped[str] = mapped_column(String(32), comment='产品映射状态mapped、ambiguous或unmapped')
    amount: Mapped[object] = mapped_column(Numeric(24,8), comment='该原始日月期间的产品总费用，保留负退款')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='当前产品行创建UTC时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='当前产品行最后更新UTC时间')
    __table_args__ = (UniqueConstraint('period_id','row_no',name='uk_tencent_item_row'), _table_args('原始期间全量产品行，未映射和同名行保持独立'))


class _SvgRecord:
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment='记录自增标识')
    create_time: Mapped[datetime] = mapped_column(DateTime, server_default=sql_text('CURRENT_TIMESTAMP'), comment='记录创建 UTC 时间')
    update_time: Mapped[datetime] = mapped_column(DateTime, server_default=_UpdateTimestamp('CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP'), comment='记录更新 UTC 时间')


class SvgSender(_SvgRecord, Base):
    __tablename__ = 'svg_sender'
    account: Mapped[str | None] = mapped_column(String(191), comment='发送方账号，仅历史未补录时为空，填入后不可修改')
    key_mask: Mapped[str | None] = mapped_column(String(13), comment='当前上传密钥前五位和后四位组成的掩码')
    name: Mapped[str] = mapped_column(String(80), comment='发送方系统名称')
    secret_hash: Mapped[str] = mapped_column(String(64), comment='仅用于上传的高熵密钥校验摘要')
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, comment='上传密钥停用 UTC 时间，空表示启用')
    __table_args__ = (UniqueConstraint('name', name='uk_svg_sender_name'), _table_args('SVG 上传发送方'))


class SvgPrompt(_SvgRecord, Base):
    __tablename__ = 'svg_prompt'
    text: Mapped[str] = mapped_column(Text, comment='全局画面内容检测标准，按版本只追加')
    actor: Mapped[str] = mapped_column(String(191), comment='发布该版本的管理员飞书标识')
    __table_args__ = _table_args('SVG 检测提示词版本，主键即版本号')


class SvgInspection(_SvgRecord, Base):
    __tablename__ = 'svg_inspection'
    public_id: Mapped[str] = mapped_column(String(32), comment='对外收件编号')
    sender_id: Mapped[int] = mapped_column(Integer, comment='发送方标识，轮换密钥后保持不变')
    idempotency_hash: Mapped[str] = mapped_column(String(64), comment='同一发送方的提交编号摘要')
    fingerprint: Mapped[str] = mapped_column(String(64), comment='文件、参考图、名称及发送时间的综合摘要')
    file_name: Mapped[str] = mapped_column(String(255), comment='展示用原始文件名称，不用于构造对象路径')
    object_prefix: Mapped[str] = mapped_column(String(255), comment='本次收件在私有 COS 桶的对象目录')
    reference_type: Mapped[str | None] = mapped_column(String(16), comment='已核验参考图媒体类型，空表示未提供')
    sent_at: Mapped[datetime] = mapped_column(DateTime, comment='发送方声明的发送 UTC 时间')
    received_at: Mapped[datetime] = mapped_column(DateTime, comment='首次接收 UTC 时间，按北京时间归档')
    prompt_id: Mapped[int | None] = mapped_column(Integer, comment='检测使用的提示词版本，空表示尚未配置')
    model: Mapped[str] = mapped_column(String(100), comment='本次调用的火山方舟模型标识')
    status: Mapped[str] = mapped_column(String(16), comment='收件中、待配置、排队、检测中、合格、不合格、待复核或检测失败')
    reason: Mapped[str | None] = mapped_column(Text, comment='模型原始判定依据或安全的失败原因')
    issues: Mapped[list | None] = mapped_column(JSON, comment='模型返回的具体画面问题列表')
    is_rendered: Mapped[bool] = mapped_column(_UnsignedBoolean(), server_default=sql_text('0'), comment='预览图是否已写入 COS，1 是 0 否')
    attempts: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), server_default=sql_text('0'), comment='本轮检测尝试次数，含首次执行')
    due_at: Mapped[datetime | None] = mapped_column(DateTime, comment='最早重试时间或执行租约到期 UTC 时间')
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, comment='本轮检测完成或最终失败的 UTC 时间')
    notice_id: Mapped[str | None] = mapped_column(String(32), comment='本轮异常消息的飞书去重标识')
    notice_config: Mapped[str | None] = mapped_column(String(32), comment='生成异常消息时的群配置版本，防止改群后误投')
    notice_due: Mapped[datetime | None] = mapped_column(DateTime, comment='下一次群通知尝试或租约截止的 UTC 时间')
    notice_attempts: Mapped[int] = mapped_column(Integer, server_default=sql_text('0'), comment='本轮飞书群通知尝试次数')
    notice_status: Mapped[str | None] = mapped_column(String(16), comment='群通知状态，待发送、已发送、失败或取消，空表示无需通知')
    claim: Mapped[str | None] = mapped_column(String(32), comment='当前领取标识，阻止过期任务覆盖新结果')
    __table_args__ = (
        UniqueConstraint('public_id', name='uk_svg_public_id'),
        UniqueConstraint('sender_id', 'idempotency_hash', name='uk_svg_sender_submission'),
        Index('idx_svg_notice_due', 'notice_due', 'id'),
        Index('idx_svg_received', 'received_at', 'id'),
        Index('idx_svg_sender_received', 'sender_id', 'received_at'),
        Index('idx_svg_status_due', 'status', 'due_at'),
        _table_args('SVG 收件及异步内容检测记录'),
    )


class SvgApiCall(_SvgRecord, Base):
    __tablename__ = 'svg_api_call'
    request_id: Mapped[str] = mapped_column(String(32), comment='服务端生成的单次 HTTP 请求关联标识')
    actor: Mapped[str | None] = mapped_column(String(220), comment='已核验发送方或管理员标识，未认证为空')
    operation: Mapped[str] = mapped_column(String(80), comment='服务端声明的接口动作编码')
    method: Mapped[str] = mapped_column(String(16), comment='实际请求方法')
    route: Mapped[str] = mapped_column(String(160), comment='路由模板，不包含用户参数')
    status_code: Mapped[int | None] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), comment='响应状态码，未观察到响应为空')
    started_at: Mapped[datetime] = mapped_column(DateTime, comment='本次请求接收 UTC 时间')
    finished_at: Mapped[datetime] = mapped_column(DateTime, comment='请求结束 UTC 时间')
    duration_ms: Mapped[int] = mapped_column(Integer().with_variant(INTEGER(unsigned=True), 'mysql'), comment='单调时钟测得的处理毫秒数')
    __table_args__ = (UniqueConstraint('request_id', name='uk_svg_request_id'),
                      Index('idx_svg_call_started', 'started_at'), _table_args('SVG 接口调用审计，仅保存安全元数据'))
