"""保存京东回调原始请求体。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMBLOB

revision = '0032_jd_push_body'
down_revision = '0031_jd_tokens'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'jd_push_body',
        sa.Column('request_id', sa.String(32), primary_key=True, comment='关联京东推送历史的请求编号'),
        sa.Column('received_ms', sa.BigInteger, nullable=False, comment='回调接收时间毫秒'),
        sa.Column('raw_body', MEDIUMBLOB(), nullable=False, comment='京东 POST 请求体原始字节，含明文凭据'),
        mysql_engine='InnoDB', mysql_charset='utf8mb4', mysql_collate='utf8mb4_general_ci',
        comment='京东推送原文，每次请求保存一份',
    )


def downgrade():
    if not context.is_offline_mode() and context.get_revision_argument() not in (down_revision, '-1'):
        # 0030 的检查只读。在 MySQL 自动提交删表前执行跨版本回退检查。
        ScriptDirectory.from_config(context.config).get_revision('0030_change_field_labels').module.downgrade()
    op.drop_table('jd_push_body')
