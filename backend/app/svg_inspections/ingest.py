"""先预留幂等记录，在数据库事务外写 COS，确认完成后才对列表和任务可见。"""
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets

from fastapi import HTTPException
from python_multipart.exceptions import MultipartParseError
from sqlalchemy import select, func
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.persistence.models import SvgPrompt, SvgSender, SvgInspection
from . import render
from .storage import Storage, StorageError, reference_path

LIMIT = 5 * 1024 * 1024
BODY_LIMIT = 2 * LIMIT + 16384
BEIJING = timedelta(hours=8)
RETENTION = timedelta(days=180)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def fail(status, code, message):
    raise HTTPException(status, {'code': code, 'message': message})


async def form_parts(request):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'multipart/form-data':
        fail(415, 'MULTIPART_REQUIRED', '请使用 multipart/form-data 上传文件')
    tokens = request.headers.getlist('idempotency-key')
    if len(tokens) != 1 or not re.fullmatch('[!-~]{1,128}', tokens[0]):
        fail(422, 'INVALID_SUBMISSION', '请提供有效的 Idempotency-Key')
    message = 'SVG 和参考图各限 5 MB'
    length = request.headers.get('content-length', '0')
    if not re.fullmatch('[0-9]{1,10}', length) or int(length) > BODY_LIMIT:
        fail(413, 'FILE_TOO_LARGE', message)

    async def bounded():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > BODY_LIMIT:
                raise MultiPartException(message)
            yield chunk

    try:
        form = await MultiPartParser(request.headers, bounded(), max_files=2, max_fields=1, max_part_size=128).parse()
    except MultiPartException as exc:
        if exc.message == message:
            fail(413, 'FILE_TOO_LARGE', message)
        fail(422, 'INVALID_FORM', '上传表单格式错误')
    except (MultipartParseError, ValueError, LookupError):
        fail(422, 'INVALID_FORM', '上传表单格式错误')
    try:
        file, ref, sent = form.get('file'), form.get('reference_image'), form.get('sent_at')
        if (len(form.multi_items()) != len(form) or set(form) - {'file', 'reference_image', 'sent_at'}
                or not isinstance(file, UploadFile) or (ref is not None and not isinstance(ref, UploadFile))
                or not isinstance(sent, str) or 'T' not in sent.upper()):
            fail(422, 'INVALID_FIELDS', '请提供 file、sent_at 和可选 reference_image')
        if file.size > LIMIT or (ref and ref.size > LIMIT):
            fail(413, 'FILE_TOO_LARGE', message)
        name = file.filename or ''
        if not re.fullmatch(r'[^/\\\x00-\x1f]{1,251}\.svg', name, re.I):
            fail(422, 'INVALID_NAME', '请使用有效的 .svg 文件名')
        try:
            dt = datetime.fromisoformat(sent)
            if not dt.tzinfo:
                raise ValueError
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            if dt.year < 1000:
                raise ValueError
        except (ValueError, OverflowError):
            fail(422, 'INVALID_TIME', 'sent_at 需要带时区的日期时间')
        return tokens[0], name, dt, await file.read(), await ref.read() if ref else None
    finally:
        await form.close()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def receipt(row):
    return {'inspection_id': row.public_id, 'status': 'accepted', 'received_at': row.received_at.isoformat() + 'Z'}


def accept(sessions, settings, sender, token, name, sent, svg, reference):
    if not settings.svg_cos_prefix:
        fail(503, 'COS_UNAVAILABLE', '未配置 SVG 存储目录')
    try:
        render.validate(svg)
        media = render.reference_type(reference) if reference is not None else None
    except ValueError as exc:
        fail(422, 'INVALID_IMAGE', str(exc))
    fingerprint = digest(f'{sent}|{digest(svg)}|{digest(reference or b"")}|{name}'.encode())
    token_hash = digest(token.encode())
    now = utcnow()
    claim = secrets.token_hex(16)
    with sessions.begin() as db:
        current = db.get(SvgSender, sender.id, with_for_update=True)
        if not current or current.revoked_at or current.secret_hash != sender.secret_hash:
            fail(401, 'INVALID_SVG_KEY', '上传凭据无效或已停用')
        row = db.scalar(select(SvgInspection).filter_by(sender_id=sender.id, idempotency_hash=token_hash))
        if row:
            if row.fingerprint != fingerprint:
                fail(409, 'SUBMISSION_CONFLICT', '该提交编号已用于其他内容')
            if row.status != 'uploading':
                return receipt(row)
            if row.due_at and row.due_at > now:
                fail(409, 'IN_PROGRESS', '正在接收，请稍后使用相同编号重试')
        else:
            recent = db.scalar(select(func.count()).select_from(SvgInspection).where(
                SvgInspection.sender_id == sender.id, SvgInspection.received_at >= now - timedelta(minutes=1)))
            if recent >= 30:
                fail(429, 'RATE_LIMITED', '提交过于频繁，请稍后再试')
            public_id = secrets.token_hex(16)
            row = SvgInspection(public_id=public_id, sender_id=sender.id, idempotency_hash=token_hash,
                                fingerprint=fingerprint, file_name=name, status='uploading', sent_at=sent,
                                reference_type=media)
        row.received_at = now
        row.model = settings.svg_ark_model
        row.prompt_id = db.scalar(select(func.max(SvgPrompt.id)))
        row.object_prefix = (f'{settings.svg_cos_prefix}/{now + BEIJING:%Y/%m/%d}/'
                             f'{sender.id}/{row.public_id}/')
        row.claim, row.due_at = claim, now + timedelta(minutes=2)
        db.add(row)
        db.flush()
        db.expunge(row)
    storage = Storage(settings)
    error = None
    try:
        storage.put(row.object_prefix + 'original.svg', svg, 'image/svg+xml')
        if reference:
            storage.put(reference_path(row), reference, media)
    except StorageError as exc:
        error = str(exc)
    with sessions.begin() as db:
        stored = db.get(SvgInspection, row.id, with_for_update=True)
        if not stored or stored.claim != claim:
            fail(409, 'IN_PROGRESS', '请使用相同编号重试')
        stored.claim = stored.due_at = None
        if not error:
            stored.status = 'queued' if row.prompt_id else 'waiting'
    if error:
        fail(503, 'COS_UNAVAILABLE', error)
    return receipt(row)
