"""收件记录本身即持久化队列。渲染、COS 与模型请求均在数据库事务之外执行。"""
from datetime import timedelta
import logging
import secrets
import time

from sqlalchemy import and_, delete, or_, select, update

from app.config import get_settings
from app.dependencies import get_runtime, require_initialized
from app.persistence.models import SvgInspection as Job, SvgPrompt, SvgApiCall
from . import notifications
from .ark import evaluate, ModelError
from .ingest import RETENTION, utcnow
from .render import render
from .storage import Storage, StorageError, reference_path

log = logging.getLogger('evolution.svg.worker')


def claim_one(sessions):
    now = utcnow()
    with sessions.begin() as db:
        # 首次发布前的任务固定绑定第一版，即使处理前已连续发布多个版本。
        first = db.get(SvgPrompt, 1)
        waiting = Job.status == 'waiting'
        if first is None:
            waiting = and_(waiting, Job.is_rendered.is_(False))
        stmt = select(Job).where(
            or_(Job.status.in_(['queued', 'running']), waiting),
            or_(Job.due_at.is_(None), Job.due_at <= now), Job.received_at > now - RETENTION,
        ).order_by(Job.id).limit(1).with_for_update(skip_locked=True)
        job = db.scalar(stmt)
        if not job:
            return None
        if not job.prompt_id and first:
            job.prompt_id = 1
        prompt = db.get(SvgPrompt, job.prompt_id).text if job.prompt_id else None
        job.claim = secrets.token_hex(16)
        job.status = 'running'
        job.due_at = now + timedelta(minutes=5)
        job.attempts += 1
        db.flush()
        db.expunge(job)
        return job, prompt


def save(sessions, job, **fields):
    with sessions.begin() as db:
        if fields.get('status') in ('pass', 'fail', 'review', 'error'):
            fields.update(notifications.completion(db, fields['status'], utcnow()))
        return db.execute(update(Job).where(Job.id == job.id, Job.claim == job.claim,
                                            Job.status == 'running', Job.due_at > utcnow())
                          .values(**fields)).rowcount == 1


def process_one(sessions, settings):
    claimed = claim_one(sessions)
    if not claimed:
        return False
    job, prompt = claimed
    storage = Storage(settings)
    preview_path = job.object_prefix + 'preview.png'
    try:
        if job.attempts > 3:
            raise ModelError('检测任务多次中断', False)
        if job.is_rendered:
            preview = storage.get(preview_path)
        else:
            preview = render(storage.get(job.object_prefix + 'original.svg'))
            preview = storage.publish_preview(preview_path, preview)
            if not save(sessions, job, is_rendered=True):
                return True
        if not prompt:
            save(sessions, job, status='waiting', claim=None, due_at=None, attempts=0, reason=None)
            return True
        reference = storage.get(reference_path(job)) if job.reference_type else None
        verdict = evaluate(settings, job.model, prompt, preview, reference, job.reference_type)
    except (StorageError, ModelError, ValueError) as exc:
        transient = isinstance(exc, StorageError) or isinstance(exc, ModelError) and exc.transient
        retry = transient and job.attempts < 3
        due = utcnow() + timedelta(seconds=30 * job.attempts) if retry else None
        log.log(logging.WARNING if retry else logging.ERROR,
                'svg.attempt.failed id=%s attempt=%s type=%s retry=%s',
                job.public_id, job.attempts, type(exc).__name__, retry)
        save(sessions, job, status='queued' if retry else 'error', claim=None, due_at=due, reason=str(exc))
    else:
        save(sessions, job, status=verdict.verdict, reason=verdict.reason,
             issues=verdict.issues, due_at=None, claim=None)
    return True


def expire_batch(sessions):
    """空闲时小批量回收本模块元数据。对象由 COS 指定前缀的生命周期管理。"""
    now = utcnow()
    more = False
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.received_at <= now - RETENTION,
                                     Job.status.in_(['queued', 'running', 'waiting']))
                   .values(status='error', reason='文件已过期', claim=None, due_at=None))
        for model, stamp in ((Job, Job.received_at), (SvgApiCall, SvgApiCall.started_at)):
            ids = list(db.scalars(select(model.id).where(stamp <= now - timedelta(days=365))
                                  .order_by(stamp).limit(200).with_for_update(skip_locked=True)))
            if ids:
                more |= len(ids) == 200
                db.execute(delete(model).where(model.id.in_(ids)))
                log.info('svg.retention table=%s rows=%s', model.__tablename__, len(ids))
    return more


def main():
    logging.basicConfig(level=logging.INFO)
    cleanup_after = 0
    while True:
        try:
            runtime, settings = get_runtime(), get_settings()
            if runtime and settings.svg_cos_bucket and settings.svg_cos_prefix:
                require_initialized(runtime)
                try:
                    delivered = notifications.deliver_one(runtime.sessions, settings)
                except Exception as exc:
                    log.error('svg.notice.unavailable type=%s', type(exc).__name__)
                    delivered = False
                if process_one(runtime.sessions, settings) or delivered:
                    continue
                if time.monotonic() >= cleanup_after:
                    more = expire_batch(runtime.sessions)
                    cleanup_after = time.monotonic() + (4 if more else 3600)
                time.sleep(4)
                continue
        except Exception as exc:
            log.error('svg.worker.unavailable type=%s', type(exc).__name__)
        time.sleep(30)


if __name__ == '__main__':
    main()
