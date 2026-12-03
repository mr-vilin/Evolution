"""保存本地部门资料及租户令牌缓存。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa


revision = '0029_department_details'
down_revision = '0028_sync_result_queries'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('department', sa.Column('leaders', sa.JSON(none_as_null=True), nullable=True,
                  comment='完整负责人及主副身份；空数组表示未设置，空值表示待同步'))
    op.add_column('department', sa.Column('chat_id', sa.String(191), nullable=True,
                  comment='部门群标识；空字符串表示未绑定，空值表示待同步'))
    op.create_table('feishu_tenant_token',
                    sa.Column('scope', sa.String(64), primary_key=True, comment='环境、应用及租户标识的摘要'),
                    sa.Column('ciphertext', sa.Text(), nullable=True, comment='租户访问令牌的认证加密密文'),
                    sa.Column('expires_at', sa.BigInteger(), nullable=True, comment='飞书令牌到期的UTC纪元秒'),
                    mysql_engine='InnoDB', mysql_charset='utf8mb4', mysql_collate='utf8mb4_general_ci',
                    comment='飞书租户令牌跨进程缓存')


def downgrade():
    if not context.is_offline_mode():
        scripts = ScriptDirectory.from_config(context.config)
        argument = context.get_revision_argument()
        # 旧迁移也会读取相同的相对步数。-5 起至少有一个下游迁移会检查财务证据。
        relative = isinstance(argument, str) and argument.startswith('-')
        if relative:
            check_evidence = int(argument[1:]) >= 5
        else:
            target = scripts.get_revision(argument)
            check_evidence = target is None or target.revision < '0020_tencent_history'
        if check_evidence:
            scripts.get_revision('0020_tencent_history').module.check_downgrade(argument)
    op.drop_table('feishu_tenant_token')
    op.drop_column('department', 'chat_id')
    op.drop_column('department', 'leaders')
