"""腾讯云账号页面登记的凭据密文及脱敏展示值。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0033_tencent_credentials'
down_revision = '0032_jd_push_body'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE tencent_account
        ADD credential_ciphertext TEXT NULL COMMENT '独立密钥加密的腾讯云凭据对',
        ADD secret_id_masked VARCHAR(12) NULL COMMENT '腾讯云密钥编号的前后四位脱敏展示值',
        ADD secret_key_masked VARCHAR(12) NULL COMMENT '腾讯云密钥的前后四位脱敏展示值'""")


def downgrade():
    if not context.is_offline_mode():
        if context.get_revision_argument() not in (down_revision, '-1'):
            ScriptDirectory.from_config(context.config).get_revision('0030_change_field_labels').module.downgrade()
        if op.get_bind().scalar(sa.text('SELECT 1 FROM tencent_account WHERE credential_ciphertext IS NOT NULL LIMIT 1')):
            raise RuntimeError('TENCENT_CREDENTIAL_DOWNGRADE_EVIDENCE')
    op.execute('ALTER TABLE tencent_account DROP credential_ciphertext, DROP secret_id_masked, DROP secret_key_masked')
