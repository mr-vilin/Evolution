"""独立上传凭据、提示词版本、收件任务及接口调用记录。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = "0041_svg_inspections"
down_revision = "0040_wechat_comment_alignment"
TABLES = ("svg_sender", "svg_prompt", "svg_inspection", "svg_api_call")


def upgrade():
    if not context.is_offline_mode():
        connection = op.get_bind()
        if any(sa.inspect(connection).has_table(name) for name in TABLES):
            raise RuntimeError("SVG_TABLE_ALREADY_EXISTS")
    # 固化 MySQL DDL，历史迁移不依赖运行时 ORM。
    op.execute("""CREATE TABLE svg_sender (
        name VARCHAR(80) NOT NULL COMMENT '发送方系统名称',
        secret_hash VARCHAR(64) NOT NULL COMMENT '仅用于上传的高熵密钥校验摘要',
        revoked_at DATETIME COMMENT '上传密钥停用 UTC 时间，空表示启用',
        id INTEGER NOT NULL COMMENT '记录自增标识' AUTO_INCREMENT,
        create_time DATETIME NOT NULL COMMENT '记录创建 UTC 时间' DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME NOT NULL COMMENT '记录更新 UTC 时间' DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        CONSTRAINT uk_svg_sender_name UNIQUE (name)
)ENGINE=InnoDB COMMENT='SVG 上传发送方' CHARSET=utf8mb4 COLLATE utf8mb4_general_ci""")

    op.execute("""CREATE TABLE svg_prompt (
        text TEXT NOT NULL COMMENT '全局画面内容检测标准，按版本只追加',
        actor VARCHAR(191) NOT NULL COMMENT '发布该版本的管理员飞书标识',
        id INTEGER NOT NULL COMMENT '记录自增标识' AUTO_INCREMENT,
        create_time DATETIME NOT NULL COMMENT '记录创建 UTC 时间' DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME NOT NULL COMMENT '记录更新 UTC 时间' DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (id)
)ENGINE=InnoDB COMMENT='SVG 检测提示词版本，主键即版本号' CHARSET=utf8mb4 COLLATE utf8mb4_general_ci""")

    op.execute("""CREATE TABLE svg_inspection (
        public_id VARCHAR(32) NOT NULL COMMENT '对外收件编号',
        sender_id INTEGER NOT NULL COMMENT '发送方标识，轮换密钥后保持不变',
        idempotency_hash VARCHAR(64) NOT NULL COMMENT '同一发送方的提交编号摘要',
        fingerprint VARCHAR(64) NOT NULL COMMENT '文件、参考图、名称及发送时间的综合摘要',
        file_name VARCHAR(255) NOT NULL COMMENT '展示用原始文件名称，不用于构造对象路径',
        object_prefix VARCHAR(255) NOT NULL COMMENT '本次收件在私有 COS 桶的对象目录',
        reference_type VARCHAR(16) COMMENT '已核验参考图媒体类型，空表示未提供',
        sent_at DATETIME NOT NULL COMMENT '发送方声明的发送 UTC 时间',
        received_at DATETIME NOT NULL COMMENT '首次接收 UTC 时间，按北京时间归档',
        prompt_id INTEGER COMMENT '检测使用的提示词版本，空表示尚未配置',
        model VARCHAR(100) NOT NULL COMMENT '本次调用的火山方舟模型标识',
        status VARCHAR(16) NOT NULL COMMENT '收件中、待配置、排队、检测中、合格、不合格、待复核或检测失败',
        reason TEXT COMMENT '模型原始判定依据或安全的失败原因',
        issues JSON COMMENT '模型返回的具体画面问题列表',
        is_rendered TINYINT UNSIGNED NOT NULL COMMENT '预览图是否已写入 COS，1 是 0 否' DEFAULT 0,
        attempts INTEGER UNSIGNED NOT NULL COMMENT '本轮检测尝试次数，含首次执行' DEFAULT 0,
        due_at DATETIME COMMENT '最早重试时间或执行租约到期 UTC 时间',
        claim VARCHAR(32) COMMENT '当前领取标识，阻止过期任务覆盖新结果',
        id INTEGER NOT NULL COMMENT '记录自增标识' AUTO_INCREMENT,
        create_time DATETIME NOT NULL COMMENT '记录创建 UTC 时间' DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME NOT NULL COMMENT '记录更新 UTC 时间' DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        CONSTRAINT uk_svg_public_id UNIQUE (public_id),
        CONSTRAINT uk_svg_sender_submission UNIQUE (sender_id, idempotency_hash)
)ENGINE=InnoDB COMMENT='SVG 收件及异步内容检测记录' CHARSET=utf8mb4 COLLATE utf8mb4_general_ci""")
    op.execute("CREATE INDEX idx_svg_received ON svg_inspection (received_at, id)")
    op.execute("CREATE INDEX idx_svg_sender_received ON svg_inspection (sender_id, received_at)")
    op.execute("CREATE INDEX idx_svg_status_due ON svg_inspection (status, due_at)")

    op.execute("""CREATE TABLE svg_api_call (
        request_id VARCHAR(32) NOT NULL COMMENT '服务端生成的单次 HTTP 请求关联标识',
        actor VARCHAR(220) COMMENT '已核验发送方或管理员标识，未认证为空',
        operation VARCHAR(80) NOT NULL COMMENT '服务端声明的接口动作编码',
        method VARCHAR(16) NOT NULL COMMENT '实际请求方法',
        route VARCHAR(160) NOT NULL COMMENT '路由模板，不包含用户参数',
        status_code INTEGER UNSIGNED COMMENT '响应状态码，未观察到响应为空',
        started_at DATETIME NOT NULL COMMENT '本次请求接收 UTC 时间',
        finished_at DATETIME NOT NULL COMMENT '请求结束 UTC 时间',
        duration_ms INTEGER UNSIGNED NOT NULL COMMENT '单调时钟测得的处理毫秒数',
        id INTEGER NOT NULL COMMENT '记录自增标识' AUTO_INCREMENT,
        create_time DATETIME NOT NULL COMMENT '记录创建 UTC 时间' DEFAULT CURRENT_TIMESTAMP,
        update_time DATETIME NOT NULL COMMENT '记录更新 UTC 时间' DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        CONSTRAINT uk_svg_request_id UNIQUE (request_id)
)ENGINE=InnoDB COMMENT='SVG 接口调用审计，仅保存安全元数据' CHARSET=utf8mb4 COLLATE utf8mb4_general_ci""")
    op.execute("CREATE INDEX idx_svg_call_started ON svg_api_call (started_at)")


def downgrade():
    if context.is_offline_mode():
        raise RuntimeError("SVG_DOWNGRADE_REQUIRES_ONLINE_CHECK")
    connection = op.get_bind()
    for name in TABLES:
        if connection.execute(sa.text(f"SELECT 1 FROM {name} LIMIT 1")).first():
            raise RuntimeError("SVG_HISTORY_IN_USE")
    scripts = ScriptDirectory.from_config(context.config)
    steps = {s.revision for s in scripts.iterate_revisions(
        revision, context.get_revision_argument(), select_for_downgrade=True)}
    if down_revision in steps:
        scripts.get_revision(down_revision).module._assert_expected_comments(connection)
    if "0039_wechat_shipping_retry" in steps:
        scripts.get_revision("0039_wechat_shipping_retry").module.check_downgrade(revision)
    for name in reversed(TABLES):
        op.drop_table(name)
