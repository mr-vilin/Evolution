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
