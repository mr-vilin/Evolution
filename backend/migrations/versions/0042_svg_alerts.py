"""智商检测账号、密钥掩码、完成时间和异常投递状态。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0042_svg_alerts'
down_revision = '0041_svg_inspections'


def upgrade():
    op.execute("""ALTER TABLE svg_sender
        ADD COLUMN account VARCHAR(191) COMMENT '发送方账号，仅历史未补录时为空，填入后不可修改',
        ADD COLUMN key_mask VARCHAR(13) COMMENT '当前上传密钥前五位和后四位组成的掩码'""")
    op.execute("""ALTER TABLE svg_inspection
        ADD COLUMN checked_at DATETIME COMMENT '本轮检测完成或最终失败的 UTC 时间',
        ADD COLUMN notice_id VARCHAR(32) COMMENT '本轮异常消息的飞书去重标识',
        ADD COLUMN notice_config VARCHAR(32) COMMENT '生成异常消息时的群配置版本，防止改群后误投',
        ADD COLUMN notice_due DATETIME COMMENT '下一次群通知尝试或租约截止的 UTC 时间',
        ADD COLUMN notice_attempts INT NOT NULL DEFAULT 0 COMMENT '本轮飞书群通知尝试次数',
        ADD COLUMN notice_status VARCHAR(16) COMMENT '群通知状态，待发送、已发送、失败或取消，空表示无需通知',
        ADD INDEX idx_svg_notice_due (notice_due, id)""")
    # 0041 的判定终态最后一次更新即写入判定。没有检测结论的历史记录不推算时间。
    op.execute("""UPDATE svg_inspection SET checked_at=update_time, update_time=update_time
                  WHERE status IN ('pass','fail','review')""")
    # 仅拆分明确的“名称 [账号]”。沿用表的排序规则，名称已占用或多条同名均留待人工补录。
    op.execute("""UPDATE svg_sender s
        LEFT JOIN svg_sender other ON other.id<>s.id AND
            TRIM(SUBSTRING_INDEX(other.name,' [',1))=TRIM(SUBSTRING_INDEX(s.name,' [',1))
        SET s.account=TRIM(TRAILING ']' FROM SUBSTRING_INDEX(s.name,' [',-1)),
            s.name=TRIM(SUBSTRING_INDEX(s.name,' [',1)), s.update_time=s.update_time
        WHERE other.id IS NULL AND RIGHT(s.name,1)=']'
          AND INSTR(s.name,' [')>1 AND CHAR_LENGTH(SUBSTRING_INDEX(s.name,' [',-1))>1
          AND CHAR_LENGTH(s.name)-CHAR_LENGTH(REPLACE(s.name,'[',''))=1
          AND CHAR_LENGTH(s.name)-CHAR_LENGTH(REPLACE(s.name,']',''))=1
          AND SUBSTRING_INDEX(s.name,' [',-1) NOT REGEXP '[[:space:]]'
          AND TRIM(SUBSTRING_INDEX(s.name,' [',1))<>''""")


def check_downgrade():
    if context.is_offline_mode():
        raise RuntimeError('SVG_DOWNGRADE_REQUIRES_ONLINE_CHECK')
    db = op.get_bind()
    scripts = ScriptDirectory.from_config(context.config)
    steps = {s.revision for s in scripts.iterate_revisions(
        revision, context.get_revision_argument(), select_for_downgrade=True)}
    if down_revision in steps:
        for table in scripts.get_revision(down_revision).module.TABLES:
            if db.execute(sa.text(f'SELECT 1 FROM {table} LIMIT 1')).first():
                raise RuntimeError('SVG_HISTORY_IN_USE')
        if '0040_wechat_comment_alignment' in steps:
            scripts.get_revision('0040_wechat_comment_alignment').module._assert_expected_comments(db)
        if '0039_wechat_shipping_retry' in steps:
            scripts.get_revision('0039_wechat_shipping_retry').module.check_downgrade(revision)
    if db.execute(sa.text("""SELECT 1 FROM svg_sender WHERE account IS NOT NULL OR key_mask IS NOT NULL
        UNION ALL SELECT 1 FROM svg_inspection WHERE checked_at IS NOT NULL OR notice_status IS NOT NULL
        UNION ALL SELECT 1 FROM system_setting WHERE setting_key='svg_feishu_group' LIMIT 1""")).first():
        raise RuntimeError('SVG_ALERT_HISTORY_IN_USE')


def downgrade():
    check_downgrade()
    op.execute("""ALTER TABLE svg_inspection DROP INDEX idx_svg_notice_due,
        DROP COLUMN checked_at, DROP COLUMN notice_id, DROP COLUMN notice_config, DROP COLUMN notice_due,
        DROP COLUMN notice_attempts, DROP COLUMN notice_status""")
    op.execute("ALTER TABLE svg_sender DROP COLUMN account, DROP COLUMN key_mask")
