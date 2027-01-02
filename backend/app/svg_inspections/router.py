"""上传凭据仅在本模块识别。管理操作沿用管理员会话及 CSRF。"""
from datetime import date, datetime, timedelta
from typing import Literal
import json
import logging
import time
import hashlib
import hmac
import re
import secrets

from anyio import CancelScope
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.security import HTTPBearer
from starlette.datastructures import MutableHeaders
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func, update
from sqlalchemy.exc import IntegrityError

from app.dependencies import get_admin_identity, get_runtime, require_admin_write, require_initialized
from app.config import get_settings
from app.persistence.models import ChangeLog, SystemSetting, SvgPrompt, SvgSender, SvgApiCall, SvgInspection
from . import notifications
from .ingest import BEIJING, RETENTION, utcnow, fail, form_parts, accept
from .storage import Storage, StorageError, reference_path

ADMIN = '/admin/api/svg-inspections'
UPLOAD = '/api/v1/svg-inspections'
log = logging.getLogger('uvicorn.error.evolution.svg')


def capture_runtime(request: Request, runtime=Depends(get_runtime)):
    if runtime:
        request.state.svg_sessions = runtime.sessions


def capture_admin(request: Request, identity=Depends(get_admin_identity)):
    request.state.svg_actor = 'admin:' + identity.open_id


router = APIRouter(tags=['SVG 检测'], dependencies=[Depends(capture_runtime)])
admin = APIRouter(dependencies=[Depends(capture_admin)])


class SvgAuditMiddleware:
    """在最后一块响应发送完成后落审计，不缓存正文或上传凭据。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not (scope['path'].startswith(ADMIN) or scope['path'] == UPLOAD):
            return await self.app(scope, receive, send)
        state = scope.setdefault('state', {})
        state['svg_request_id'] = request_id = secrets.token_hex(16)
        started, timer = utcnow(), time.monotonic()
        status, complete = None, False

        async def audited_send(message):
            nonlocal status, complete
            if message['type'] == 'http.response.start':
                status = message['status']
                headers = MutableHeaders(scope=message)
                headers.update({'X-Request-ID': request_id, 'Cache-Control': 'no-store',
                                'X-Content-Type-Options': 'nosniff'})
            await send(message)
            if message['type'] == 'http.response.body' and not message.get('more_body', False):
                complete = True

        def write_call():
            sessions = state.get('svg_sessions')
            if not sessions:
                runtime = scope['app'].dependency_overrides.get(get_runtime, get_runtime)()
                if not runtime:
                    return
                sessions = runtime.sessions
            route = scope.get('route')
            with sessions.begin() as db:
                db.add(SvgApiCall(request_id=request_id, actor=state.get('svg_actor'),
                                  operation=getattr(route, 'name', 'unknown'), method=scope['method'][:16],
                                  route=getattr(route, 'path', 'unknown'), status_code=status if complete else None,
                                  started_at=started, finished_at=utcnow(), duration_ms=int((time.monotonic() - timer) * 1000)))

        try:
            await self.app(scope, receive, audited_send)
        finally:
            try:
                with CancelScope(shield=True):
                    await run_in_threadpool(write_call)
            except Exception as exc:
                log.error('svg.audit.failed request_id=%s type=%s', request_id, type(exc).__name__)


def audit(db, auth, action, target, **facts):
    db.add(ChangeLog(object_type='svg_inspection', object_id=str(target), source='admin',
                     actor='admin:' + auth[0].open_id, committed_at=utcnow(),
                     after_data={'action': action, **facts}))


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, hide_input_in_errors=True)


class PromptInput(Input):
    version: int = Field(ge=0, strict=True)
    text: str = Field(min_length=1, max_length=12000)


def current_prompt(db):
    row = db.scalar(select(SvgPrompt).order_by(SvgPrompt.id.desc()).limit(1))
    return {'version': row.id, 'text': row.text} if row else {'version': 0, 'text': ''}


@admin.get(ADMIN + '/prompt')
def read_prompt(runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        return {'data': current_prompt(db), 'meta': {}}


@admin.put(ADMIN + '/prompt')
def save_prompt(body: PromptInput, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    try:
        with runtime.sessions.begin() as db:
            current = current_prompt(db)
            if body.version != current['version']:
                fail(409, 'STALE_PROMPT', '提示词已更新，请重新打开后再编辑')
            if body.text != current['text']:
                version = body.version + 1
                db.add(SvgPrompt(id=version, text=body.text, actor=auth[0].open_id))
                if version == 1:
                    db.execute(update(SvgInspection).where(
                        SvgInspection.status == 'waiting', SvgInspection.prompt_id.is_(None),
                        SvgInspection.received_at > utcnow() - RETENTION,
                    ).values(prompt_id=1, status='queued'))
                audit(db, auth, 'prompt.publish', version)
                current = {'version': version, 'text': body.text}
            return {'data': current, 'meta': {}}
    except IntegrityError:
        fail(409, 'STALE_PROMPT', '提示词已更新，请重新打开后再编辑')


class GroupInput(Input):
    version: str = Field(max_length=32)
    chat_id: str | None = Field(max_length=128, min_length=1)


def group_options(settings, runtime):
    try:
        with notifications.bot(settings, runtime.sessions) as client:
            return client.bot_groups()
    except RuntimeError:
        fail(503, 'FEISHU_GROUP_UNAVAILABLE', '群列表读取失败，请检查飞书机器人及群列表权限')


@admin.get(ADMIN + '/feishu-group')
def read_group(runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        return {'data': notifications.config(db), 'meta': {}}


@admin.get(ADMIN + '/feishu-groups')
def list_groups(runtime=Depends(get_runtime), settings=Depends(get_settings)):
    groups = group_options(settings, runtime)
    return {'data': [{'chat_id': key, 'name': name} for key, name in groups.items()], 'meta': {}}


@admin.put(ADMIN + '/feishu-group')
def set_group(body: GroupInput, auth=Depends(require_admin_write), runtime=Depends(get_runtime),
              settings=Depends(get_settings)):
    name = None
    if body.chat_id:
        name = group_options(settings, runtime).get(body.chat_id)
        if not name:
            fail(422, 'INVALID_CHAT', '请选择机器人已加入的飞书群')
    try:
        with runtime.sessions.begin() as db:
            current = notifications.config(db, lock=True)
            if current['version'] != body.version:
                fail(409, 'STALE_GROUP', '群配置已更新，请重新打开')
            if current['chat_id'] != body.chat_id or current['name'] != name:
                current = dict(chat_id=body.chat_id, name=name, version=secrets.token_hex(16))
                db.merge(SystemSetting(setting_key=notifications.CONFIG, value=json.dumps(current)))
                audit(db, auth, 'feishu.configure', current['version'], enabled=bool(body.chat_id))
            return {'data': current, 'meta': {}}
    except IntegrityError:
        fail(409, 'STALE_GROUP', '群配置已更新，请重新打开')


class SenderEdit(Input):
    name: str = Field(min_length=1, max_length=80, pattern=r'^[^\x00-\x1f\x7f]+$')
    account: str | None = Field(default=None, min_length=1, max_length=191, pattern=r'^[^\x00-\x1f\x7f]+$')


class SenderInput(SenderEdit):
    account: str = Field(min_length=1, max_length=191, pattern=r'^[^\x00-\x1f\x7f]+$')


def sender_info(sender):
    return {'id': sender.id, 'name': sender.name, 'account': sender.account,
            'key_mask': sender.key_mask, 'active': sender.revoked_at is None}


@admin.get(ADMIN + '/senders')
def senders(runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        return {'data': [sender_info(s) for s in db.scalars(select(SvgSender).order_by(SvgSender.id))], 'meta': {}}


def mask_key(key):
    return key[:5] + '****' + key[-4:]


def issue(db, auth, sender, action):
    secret = secrets.token_urlsafe(32)
    sender.secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    sender.revoked_at = None
    db.flush()
    key = f'svg_{sender.id}.{secret}'
    sender.key_mask = mask_key(key)
    audit(db, auth, action, sender.id, name=sender.name)
    return {'data': {**sender_info(sender), 'key': key}, 'meta': {'secret_shown_once': True}}


@admin.post(ADMIN + '/senders', status_code=201)
def create_sender(body: SenderInput, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    try:
        with runtime.sessions.begin() as db:
            sender = SvgSender(name=body.name, account=body.account)
            db.add(sender)
            return issue(db, auth, sender, 'sender.create')
    except IntegrityError:
        fail(409, 'SENDER_EXISTS', '该发送方已存在')


def lock_sender(db, sender_id):
    sender = db.get(SvgSender, sender_id, with_for_update=True)
    if not sender:
        fail(404, 'SENDER_MISSING', '发送方不存在')
    return sender


@admin.patch(ADMIN + '/senders/{sender_id}')
def edit_sender(sender_id: int, body: SenderEdit, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    try:
        with runtime.sessions.begin() as db:
            sender = lock_sender(db, sender_id)
            if sender.account is not None and 'account' in body.model_fields_set and body.account != sender.account:
                fail(409, 'ACCOUNT_IMMUTABLE', '发送方账号不可修改')
            if not sender.account and not body.account:
                fail(422, 'ACCOUNT_REQUIRED', '请补录发送方账号')
            previous = sender.name
            sender.name, sender.account = body.name, sender.account or body.account
            audit(db, auth, 'sender.edit', sender.id, previous=previous, name=sender.name)
            return {'data': sender_info(sender), 'meta': {}}
    except IntegrityError:
        fail(409, 'SENDER_EXISTS', '发送方名称已存在')


@admin.post(ADMIN + '/senders/{sender_id}/rotate')
def rotate(sender_id: int, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        sender = lock_sender(db, sender_id)
        if not sender.account:
            fail(422, 'ACCOUNT_REQUIRED', '请先补录发送方账号')
        return issue(db, auth, sender, 'sender.rotate')


@admin.post(ADMIN + '/senders/{sender_id}/revoke')
def revoke(sender_id: int, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        sender = lock_sender(db, sender_id)
        if sender.revoked_at is None:
            sender.revoked_at = utcnow()
            audit(db, auth, 'sender.revoke', sender.id)
        return {'data': sender_info(sender), 'meta': {}}


upload_key = HTTPBearer(scheme_name='SvgUploadKey', description='仅限发送方上传 Key', auto_error=False)


def authenticate(request: Request, runtime=Depends(get_runtime), auth=Depends(upload_key)):
    if not auth or len(request.headers.getlist('authorization')) != 1:
        fail(401, 'INVALID_SVG_KEY', '上传凭据无效或已停用')
    token = re.fullmatch(r'svg_([1-9][0-9]{0,9})\.([A-Za-z0-9_-]{43})', auth.credentials)
    if token and runtime:
        with runtime.sessions() as db:
            sender = db.get(SvgSender, int(token[1]))
            if sender and not sender.revoked_at and hmac.compare_digest(
                sender.secret_hash, hashlib.sha256(token[2].encode()).hexdigest()
            ):
                request.state.svg_actor = f'sender:{sender.id}'
                if not sender.key_mask:
                    db.execute(update(SvgSender).where(SvgSender.id == sender.id,
                               SvgSender.secret_hash == sender.secret_hash, SvgSender.key_mask.is_(None))
                               .values(key_mask=mask_key(auth.credentials)))
                    db.expunge(sender)
                    db.commit()
        if hasattr(request.state, 'svg_actor'):
            require_initialized(runtime)
            return sender
    fail(401, 'INVALID_SVG_KEY', '上传凭据无效或已停用')


@router.post(UPLOAD, status_code=202, summary='接收 SVG，异步检测', openapi_extra={
    'parameters': [{'in': 'header', 'name': 'Idempotency-Key', 'required': True, 'schema': {'type': 'string'}}],
    'requestBody': {'required': True, 'content': {'multipart/form-data': {'schema': {
        'type': 'object', 'required': ['file', 'sent_at'], 'properties': {
            'file': {'type': 'string', 'format': 'binary'},
            'reference_image': {'type': 'string', 'format': 'binary'},
            'sent_at': {'type': 'string', 'format': 'date-time'},
        }}}}},
})
async def receive(request: Request, sender=Depends(authenticate), settings=Depends(get_settings)):
    fields = await form_parts(request)
    result = await run_in_threadpool(accept, request.state.svg_sessions, settings, sender, *fields)
    return {'data': result, 'meta': {'request_id': request.state.svg_request_id}}

def describe(row, sender):
    return dict(inspection_id=row.public_id, sender_id=row.sender_id, sender=sender.name, account=sender.account,
                checked_at=row.checked_at.isoformat() + 'Z' if row.checked_at else None,
                notice_status=row.notice_status,
                sent_at=row.sent_at.isoformat() + 'Z', received_at=row.received_at.isoformat() + 'Z',
                file_name=row.file_name, status=row.status, reason=row.reason, issues=row.issues or [],
                has_reference=bool(row.reference_type), has_preview=bool(row.is_rendered),
                expired=row.received_at + RETENTION <= utcnow(), prompt_version=row.prompt_id, model=row.model)


@admin.get(ADMIN)
def records(day: date | None = None, sender_id: int | None = None, keyword: str = Query('', max_length=255),
            status: Literal['waiting', 'queued', 'running', 'pass', 'fail', 'review', 'error'] | None = None,
            sort: Literal['sent_at', 'received_at', 'checked_at'] = 'received_at', order: Literal['asc', 'desc'] = 'desc',
            page: int = Query(1, ge=1, le=100000), page_size: int = Query(20, ge=1, le=100),
            runtime=Depends(get_runtime)):
    day = day or (utcnow() + BEIJING).date()
    if not 1001 <= day.year <= 9998:
        fail(422, 'INVALID_DATE', '日期超出范围')
    start = datetime.combine(day, datetime.min.time()) - BEIJING
    stmt = select(SvgInspection, SvgSender).join(SvgSender, SvgInspection.sender_id == SvgSender.id).where(
        SvgInspection.status != 'uploading', SvgInspection.received_at >= start,
        SvgInspection.received_at < start + timedelta(days=1))
    if sender_id is not None:
        stmt = stmt.where(SvgInspection.sender_id == sender_id)
    if status:
        stmt = stmt.where(SvgInspection.status == status)
    if keyword.strip():
        stmt = stmt.where((SvgInspection.file_name.startswith(keyword.strip(), autoescape=True))
                          | SvgSender.name.contains(keyword.strip(), autoescape=True)
                          | SvgSender.account.contains(keyword.strip(), autoescape=True))
    column = getattr(SvgInspection, sort)
    with runtime.sessions() as db:
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        stmt = stmt.order_by(column.asc() if order == 'asc' else column.desc(), SvgInspection.id.desc())
        rows = db.execute(stmt.offset((page - 1) * page_size).limit(page_size))
        return {'data': [describe(row, sender) for row, sender in rows],
                'meta': {'total': total, 'page': page, 'page_size': page_size, 'day': day}}


def lookup(db, inspection_id, lock=False):
    stmt = select(SvgInspection).filter_by(public_id=inspection_id).where(SvgInspection.status != 'uploading')
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if not row:
        fail(404, 'NOT_FOUND', '未找到收件记录')
    return row


@admin.get(ADMIN + '/{inspection_id}')
def detail(inspection_id: str, runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        row = lookup(db, inspection_id)
        result = describe(row, db.get(SvgSender, row.sender_id))
        result['prompt'] = db.get(SvgPrompt, row.prompt_id).text if row.prompt_id else None
        return {'data': result, 'meta': {}}


def require_file(row):
    if row.received_at + RETENTION <= utcnow():
        fail(410, 'FILE_EXPIRED', '文件已过期')


@admin.get(ADMIN + '/{inspection_id}/files/{kind}')
def download(inspection_id: str, kind: Literal['source', 'reference', 'preview'],
             settings=Depends(get_settings), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        row = lookup(db, inspection_id)
        require_file(row)
        if kind == 'source':
            path, media = row.object_prefix + 'original.svg', 'text/plain'
        elif kind == 'preview' and row.is_rendered:
            path, media = row.object_prefix + 'preview.png', 'image/png'
        elif kind == 'reference' and row.reference_type:
            path, media = reference_path(row), row.reference_type
        else:
            fail(404, 'FILE_MISSING', '暂无该文件')
    try:
        content = Storage(settings).get(path)
    except StorageError as exc:
        fail(503, 'COS_UNAVAILABLE', str(exc))
    return Response(content, media_type=media, headers={'Content-Security-Policy': "default-src 'none'; sandbox"})


@admin.post(ADMIN + '/{inspection_id}/retry', status_code=202)
def retry(inspection_id: str, auth=Depends(require_admin_write), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        row = lookup(db, inspection_id, lock=True)
        require_file(row)
        if row.status != 'error':
            fail(409, 'NOT_FAILED', '仅检测失败的记录可重试')
        row.status = 'queued' if row.prompt_id else 'waiting'
        row.attempts, row.reason, row.due_at = 0, None, None
        row.checked_at = row.notice_due = row.notice_status = row.notice_config = row.notice_id = None
        row.notice_attempts = 0
        audit(db, auth, 'inspection.retry', row.public_id)
        return {'data': {'status': row.status}, 'meta': {}}


router.include_router(admin)
