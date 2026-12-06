"""切换固定日采及月度核对，保留原任务、费用与实际执行证据。"""
from alembic import context, op
from alembic.script import ScriptDirectory
import sqlalchemy as sa

revision = '0034_cost_collection'
down_revision = '0033_tencent_credentials'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE tencent_sync_config
        ADD reconcile_day INT NOT NULL DEFAULT 3 COMMENT '上月费用核对日，3至31，短月取月末',
        ADD next_collection_at DATETIME NULL COMMENT '尚未处理的下一自动计划时刻，UTC'""")
    op.execute("""ALTER TABLE tencent_sync_job
        ADD task_type VARCHAR(12) NULL COMMENT '采集类型：daily每日、monthly每月核对、manual手工',
        ADD predecessor_id INT NULL COMMENT '开始前必须结束的每日采集或前一手工账月任务'""")
    op.execute("""UPDATE tencent_sync_job SET task_type = CASE
        WHEN JSON_UNQUOTE(JSON_EXTRACT(snapshot,'$.execution_identity')) IN ('system-monthly','system-daily','system-weekly')
        THEN IF(JSON_UNQUOTE(JSON_EXTRACT(snapshot,'$.granularity'))='day','daily','monthly')
        ELSE 'manual' END WHERE kind='period'""")
    op.execute("""INSERT INTO change_log(object_type,object_id,source,before_data,after_data,committed_at)
        SELECT 'tencent_config',CAST(id AS CHAR),'collection_migration',
            JSON_OBJECT('frequency',frequency,'time',execution_time,'enabled',is_enabled,
                        'policy',run_policy,'revision',revision),NULL,UTC_TIMESTAMP()
        FROM tencent_sync_config WHERE business='cost'""")
    op.execute("""UPDATE tencent_cost_period p JOIN tencent_sync_job j ON j.id=p.latest_job_id
        SET p.coverage=JSON_SET(p.coverage,'$.reconciled',CAST('true' AS JSON)),p.update_time=p.update_time
        WHERE p.granularity='month' AND j.task_type='monthly' AND j.status='succeeded'""")
    op.execute("""UPDATE tencent_sync_config SET
        next_collection_at=IF(is_enabled AND frequency IN ('daily','weekly','monthly'),UTC_TIMESTAMP(),NULL),
        is_enabled=(is_enabled AND frequency IN ('daily','weekly','monthly')),
        frequency='collection', execution_time='00:00', run_policy=NULL, update_time=update_time
        WHERE business='cost'""")
    op.execute("""INSERT INTO tencent_sync_config
        (account_id,business,is_enabled,frequency,currency,execution_time,revision)
        SELECT a.id,'cost',0,'collection','CNY','00:00',0 FROM tencent_account a
        WHERE NOT EXISTS (SELECT 1 FROM tencent_sync_config c WHERE c.account_id=a.id AND c.business='cost')""")


def downgrade():
    if not context.is_offline_mode():
        bind=op.get_bind()
        target=context.get_revision_argument()
        if target not in (down_revision,'-1'):
            scripts=ScriptDirectory.from_config(context.config)
            scripts.get_revision('0030_change_field_labels').module.downgrade()
            if bind.scalar(sa.text('SELECT 1 FROM tencent_account WHERE credential_ciphertext IS NOT NULL LIMIT 1')):
                raise RuntimeError('TENCENT_CREDENTIAL_DOWNGRADE_EVIDENCE')
        if bind.scalar(sa.text("SELECT 1 FROM tencent_sync_job WHERE predecessor_id IS NOT NULL OR JSON_UNQUOTE(JSON_EXTRACT(snapshot,'$.task_type')) IN ('manual','monthly','daily') LIMIT 1")):
            raise RuntimeError('TENCENT_COLLECTION_DOWNGRADE_EVIDENCE: 请从升级前备份恢复')
        if bind.scalar(sa.text("""SELECT 1 FROM tencent_sync_config c WHERE frequency='collection' AND revision>0
                AND NOT EXISTS (SELECT 1 FROM change_log l WHERE l.source='collection_migration'
                AND l.object_id=CAST(c.id AS CHAR) AND c.revision=JSON_EXTRACT(l.before_data,'$.revision')) LIMIT 1""")):
            raise RuntimeError('TENCENT_COLLECTION_DOWNGRADE_EVIDENCE: 请从升级前备份恢复配置')
    op.execute("""UPDATE tencent_sync_config c JOIN change_log l ON l.object_id=CAST(c.id AS CHAR)
        AND l.source='collection_migration' SET c.frequency=JSON_UNQUOTE(JSON_EXTRACT(l.before_data,'$.frequency')),
        c.execution_time=JSON_UNQUOTE(JSON_EXTRACT(l.before_data,'$.time')),c.is_enabled=JSON_EXTRACT(l.before_data,'$.enabled'),
        c.run_policy=NULLIF(JSON_EXTRACT(l.before_data,'$.policy'),CAST('null' AS JSON)),c.update_time=c.update_time
        WHERE c.frequency='collection'""")
    op.execute("DELETE FROM tencent_sync_config WHERE frequency='collection' AND revision=0 AND NOT EXISTS (SELECT 1 FROM tencent_sync_job WHERE config_id=tencent_sync_config.id)")
    op.drop_column('tencent_sync_job','predecessor_id')
    op.drop_column('tencent_sync_job','task_type')
    op.drop_column('tencent_sync_config','next_collection_at')
    op.drop_column('tencent_sync_config','reconcile_day')
