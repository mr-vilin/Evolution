"""使用真实 MySQL 验证持久化收件、租约竞争和原始结论保护。"""
from datetime import timedelta

from sqlalchemy import select

from app.config import Settings
from app.persistence.models import SvgInspection, SvgSender, SvgPrompt
from app.svg_inspections.ingest import accept, utcnow
from app.svg_inspections.storage import Storage
from app.svg_inspections.worker import claim_one, save


def test_svg_reclaim_and_duplicate_receipt(mysql_sessions, monkeypatch):
    monkeypatch.setattr(Storage, 'put', lambda *args: None)
    with mysql_sessions.begin() as db:
        sender = SvgSender(name='合成发送方', secret_hash='test')
        db.add_all([sender, SvgPrompt(id=1, text='合成检测', actor='local')])
    settings = Settings(svg_cos_prefix='evolution/test', agent_environment='production')
    args = (mysql_sessions, settings, sender, 'ticket', '测试.svg', utcnow(), b'<svg/>', None)
    received = accept(*args)
    assert received == accept(*args)
    old, prompt = claim_one(mysql_sessions)
    assert old.object_prefix.startswith('evolution/test/')
    assert prompt == '合成检测'
    assert claim_one(mysql_sessions) is None
    with mysql_sessions.begin() as db:
        db.get(SvgInspection, old.id).due_at = utcnow() - timedelta(seconds=1)
    new, _ = claim_one(mysql_sessions)
    assert new.attempts == 2
    assert save(mysql_sessions, new, status='pass', claim=None, due_at=None)
    assert not save(mysql_sessions, old, status='fail')
    with mysql_sessions() as db:
        assert db.scalar(select(SvgInspection.status).filter_by(public_id=received['inspection_id'])) == 'pass'


def test_existing_sender_accounts_and_masks(migration_database):
    from alembic import command
    import pytest
    from sqlalchemy import text
    from app.persistence.schema_check import check_schema

    engine, config = migration_database
    command.upgrade(config, '0041_svg_inspections')
    with engine.begin() as db:
        db.execute(text("INSERT INTO svg_sender(name, secret_hash) VALUES (:name, 'unchanged')"),
                   [{'name': n} for n in ['甲 [user@example.org]', '乙', '乙 [user]', '丙 [a]', '丙 [b]', '丁 []']])
        db.execute(text("""INSERT INTO svg_inspection
            (public_id, sender_id, idempotency_hash, fingerprint, file_name, object_prefix,
             sent_at, received_at, model, status, update_time)
            VALUES (:state, 1, :state, 'hash', 'test.svg', 'fixture/', UTC_TIMESTAMP(),
                    UTC_TIMESTAMP(), 'mock', :state, '2026-12-31 10:00:00')"""),
                   [{'state': s} for s in ('pass', 'fail', 'review', 'error', 'waiting')])
    command.upgrade(config, 'head')
    assert check_schema(engine)['errors'] == []
    with engine.connect() as db:
        rows = db.execute(text('SELECT name,account,key_mask,secret_hash FROM svg_sender ORDER BY id')).all()
        assert tuple(rows[0]) == ('甲', 'user@example.org', None, 'unchanged')
        assert [r.name for r in rows[1:]] == ['乙', '乙 [user]', '丙 [a]', '丙 [b]', '丁 []']
        assert all(r.account is None for r in rows[1:])
        jobs = db.execute(text('SELECT status,checked_at,update_time,notice_status FROM svg_inspection')).all()
        assert len(jobs) == 5
        for job in jobs:
            assert job.notice_status is None
            assert str(job.update_time) == '2026-12-31 10:00:00'
            assert job.checked_at == (job.update_time if job.status in ('pass', 'fail', 'review') else None)
    with pytest.raises(RuntimeError, match='SVG_ALERT_HISTORY_IN_USE'):
        command.downgrade(config, '0041_svg_inspections')
    assert check_schema(engine)['errors'] == []
