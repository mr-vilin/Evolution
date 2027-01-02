"""智商检测异常通知。结果与待发送状态在同一事务提交，发送失败不重跑模型。"""
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
import json
import logging
import secrets

import httpx
from PIL import Image
from sqlalchemy import select, update

from app.feishu.client import FeishuClient
from app.persistence.models import SvgInspection as Job, SvgSender, SystemSetting
from .ingest import BEIJING, RETENTION, utcnow
from .storage import Storage, StorageError

log = logging.getLogger('evolution.svg.notifications')
CONFIG = 'svg_feishu_group'
ABNORMAL = {'fail': '不合格', 'review': '待复核', 'error': '检测失败'}


@contextmanager
def bot(settings, sessions):
    if not (settings.feishu_app_id and settings.feishu_app_secret and settings.feishu_tenant_key):
        raise RuntimeError('FEISHU_NOT_CONFIGURED')
    with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as http:
        yield FeishuClient.from_settings(settings, sessions, http=http)


def config(db, *, lock=False):
    row = db.get(SystemSetting, CONFIG, with_for_update=lock)
    return json.loads(row.value) if row else {'version': '', 'chat_id': None, 'name': None}


def completion(db, status, now):
    fields = dict(checked_at=now, notice_status=None, notice_attempts=0,
                  notice_due=None, notice_id=None, notice_config=None)
    if status in ABNORMAL:
        target = config(db)
        if target['chat_id']:
            fields.update(notice_status='pending', notice_due=now,
                          notice_config=target['version'], notice_id=secrets.token_hex(16))
    return fields


def message(job, sender):
    def plain(text):
        return ' '.join(text.split()).replace('<', '＜').replace('>', '＞')

    def literal(text):
        # 外部名称和账号只作为文字展示，避免插入链接、提及或改变加粗范围。
        return ''.join(('\\' + ch) if ch in '\\*_~[]`' else ch for ch in plain(text))

    def bold_line(line):
        return {'tag': 'markdown', 'content': f'**{line}**'}

    def secondary_line(line):
        return {'tag': 'div', 'text': {'tag': 'plain_text', 'content': line,
                                      'text_size': 'notation', 'text_color': 'grey'}}

    result = ABNORMAL[job.status]
    report = job.reason or '；'.join(job.issues or []) or '-'
    return {
        'schema': '2.0',
        'config': {'width_mode': 'default', 'summary': {'content': f'AI智障通知 · {result}'}},
        'header': {'template': 'red', 'title': {'tag': 'plain_text', 'content': 'AI智障通知'},
                   'icon': {'tag': 'standard_icon', 'token': 'warning_outlined'}},
        'body': {'vertical_spacing': 'small', 'elements': [
            bold_line(f'异常结果：<font color="red">{result}</font>'),
            bold_line(f'发送方：{literal(sender.name)}'),
            bold_line(f'账号：{literal(sender.account or "-")}'),
            secondary_line(f'检测时间：{job.checked_at + BEIJING:%Y-%m-%d %H:%M:%S}'),
            secondary_line(f'检测报告：{plain(report)[:3000]}'),
        ]},
    }


def card_png(data):
    """飞书预览不裁剪，超长竖图补白，保留 COS 的原始检测画面。"""
    with Image.open(BytesIO(data), formats=['PNG']) as image:
        if image.width * image.height > 1600 * 1600:
            raise ValueError('INVALID_PREVIEW_SIZE')
        image.thumbnail((1440, 1600), Image.Resampling.LANCZOS)
        width = max(image.width, (image.height * 9 + 15) // 16)
        canvas = Image.new('RGB', (width, image.height), 'white')
        rgba = image.convert('RGBA')
        canvas.paste(rgba, ((width - image.width) // 2, 0), rgba)
        output = BytesIO()
        canvas.save(output, format='PNG')
        return output.getvalue()


def attach_preview(card, client, png):
    key = client.upload_message_image(card_png(png))
    card['body']['elements'].append({
        'tag': 'img', 'img_key': key, 'scale_type': 'fit_horizontal', 'preview': True,
        'alt': {'tag': 'plain_text', 'content': '待检 SVG 画面'},
    })


def deliver_one(sessions, settings):
    now = utcnow()
    with sessions.begin() as db:
        job = db.scalar(select(Job).where(Job.notice_due <= now, Job.notice_status == 'pending')
                        .order_by(Job.notice_due, Job.id).limit(1).with_for_update(skip_locked=True))
        if not job:
            return False
        target = config(db)
        if (job.status not in ABNORMAL or not target['chat_id'] or target['version'] != job.notice_config):
            job.notice_status, job.notice_due = 'cancelled', None
            return True
        if job.notice_attempts >= 3 or now >= job.checked_at + timedelta(days=1):
            job.notice_status, job.notice_due = 'failed', None
            log.warning('svg.notice.expired id=%s', job.public_id)
            return True
        job.notice_attempts += 1
        job.notice_due = now + timedelta(minutes=2)
        job_id, event_id, attempt = job.id, job.notice_id, job.notice_attempts
        card = message(job, db.get(SvgSender, job.sender_id))
        preview = job.object_prefix + 'preview.png' if job.is_rendered and job.received_at > now - RETENTION else None
    try:
        with bot(settings, sessions) as client:
            if preview:
                try:
                    attach_preview(card, client, Storage(settings).get(preview))
                except (StorageError, OSError, ValueError, Image.DecompressionBombError, RuntimeError) as exc:
                    # 单张图不可用时仍送达异常结论，不公开 COS 地址。
                    log.warning('svg.notice.preview.failed event=%s type=%s', event_id, type(exc).__name__)
                # 图片传输期间可能已切换群、手动重检或由其他进程接管。
                with sessions.begin() as db:
                    current = db.get(Job, job_id, with_for_update=True)
                    if (not current or current.notice_id != event_id or current.notice_status != 'pending'
                            or current.notice_attempts != attempt):
                        return True
                    if config(db)['version'] != target['version']:
                        current.notice_status, current.notice_due = 'cancelled', None
                        return True
            client.send_group_card(target['chat_id'], card, event_id)
    except Exception as exc:
        log.warning('svg.notice.failed event=%s attempt=%d type=%s', event_id, attempt, type(exc).__name__)
        status = 'pending' if attempt < 3 else 'failed'
    else:
        status = 'sent'
    due = utcnow() + timedelta(seconds=30 * attempt) if status == 'pending' else None
    with sessions.begin() as db:
        db.execute(update(Job).where(Job.id == job_id, Job.notice_id == event_id,
                                     Job.notice_attempts == attempt, Job.notice_status == 'pending')
                   .values(notice_due=due, notice_status=status))
    log.info('svg.notice.finished event=%s attempt=%d status=%s', event_id, attempt, status)
    return True
