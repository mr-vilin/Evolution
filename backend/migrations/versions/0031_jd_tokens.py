"""京东当前授权与推送历史。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0031_jd_tokens'
down_revision = '0030_change_field_labels'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('jd_authorization',
        sa.Column('scope', sa.String(64), primary_key=True, nullable=False, comment='应用和商家标识的区分大小写组合摘要'),
        sa.Column('appkey', sa.String(191), nullable=False, comment='京东应用标识'),
        sa.Column('vender_id', sa.String(191), nullable=False, comment='京东商家标识'),
        sa.Column('created_ms', sa.BigInteger, nullable=False, comment='京东签发时间毫秒'),
        sa.Column('expires_ms', sa.BigInteger, nullable=False, comment='京东授权到期时间毫秒'),
        sa.Column('ciphertext', sa.Text, nullable=False, comment='当前授权令牌的认证加密密文'),
        mysql_engine='InnoDB', mysql_charset='utf8mb4', mysql_collate='utf8mb4_general_ci',
        comment='京东应用商家当前授权')
    op.create_table('jd_push_record',
        sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=True, nullable=False, comment='推送明细流水号'),
        sa.Column('request_id', sa.String(32), nullable=False, comment='服务端生成的单次接收编号'),
        sa.Column('position', sa.Integer, nullable=True, comment='推送中从一开始的条目序号，报文错误时为空'),
        sa.Column('scope', sa.String(64), nullable=True, comment='识别到的应用和商家组合摘要'),
        sa.Column('appkey', sa.String(191), nullable=True, comment='识别到的京东应用标识'),
        sa.Column('vender_id', sa.String(191), nullable=True, comment='识别到的京东商家标识'),
        sa.Column('created_ms', sa.BigInteger, nullable=True, comment='京东签发时间毫秒'),
        sa.Column('received_ms', sa.BigInteger, nullable=False, comment='本次接收时间毫秒'),
        sa.Column('result', sa.String(24), nullable=False, comment='首次、更新、重复、旧推送、冲突或失败'),
        sa.Column('reason', sa.String(160), nullable=True, comment='脱敏后的处理失败原因'),
        mysql_engine='InnoDB', mysql_charset='utf8mb4', mysql_collate='utf8mb4_general_ci',
        comment='京东授权推送处理历史')
    op.create_index('ix_jd_push_scope_id', 'jd_push_record', ['scope', 'id'])


def downgrade():
    if not context.is_offline_mode():
        # MySQL DDL 自动提交。提前执行 0030 的只读降级检查，避免旧迁移拒绝时已丢失新表。
        scripts = ScriptDirectory.from_config(context.config)
        target = context.get_revision_argument()
        if target not in (down_revision, '-1'):
            scripts.get_revision(down_revision).module.downgrade()
    op.drop_table('jd_push_record')
    op.drop_table('jd_authorization')
