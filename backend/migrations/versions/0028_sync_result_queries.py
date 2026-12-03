"""为同步结果轮询记录发布版本并索引任务变更日志。"""

from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = '0028_sync_result_queries'
down_revision = '0027_org_change_context'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('org_sync_job', sa.Column(
        'result_revision', sa.BigInteger().with_variant(mysql.BIGINT(unsigned=True), 'mysql'),
        nullable=False, server_default=sa.text('0'), comment='任务已提交的结果发布批次版本，每次发布事务递增'))
    op.create_index('ix_change_log_job_committed', 'change_log', ['job_id', 'committed_at', 'id'])


def downgrade():
    if not context.is_offline_mode():
        target = context.get_revision_argument()
        if target not in {down_revision, '0026_org_table_names', '0025_sync_schema', '0024_organization_schema',
                          '0023_remove_connection_coverage', '0022_mysql_general_ci',
                          '0021_tencent_db_conventions', '0020_tencent_history',
                          '-1', '-2', '-3', '-4', '-5', '-6', '-7', '-8'}:
            history = ScriptDirectory.from_config(context.config).get_revision('0020_tencent_history')
            history.module.check_downgrade(target)
    op.drop_index('ix_change_log_job_committed', table_name='change_log')
    op.drop_column('org_sync_job', 'result_revision')
