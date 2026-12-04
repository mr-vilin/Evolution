"""京东授权回调与后台只读查询。"""
import base64
import hashlib
import hmac
import json
import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import get_settings
from .dependencies import get_admin_identity, get_runtime
from .persistence.models import JdAuthorization, JdPushBody, JdPushRecord


router = APIRouter()
log = logging.getLogger('evolution.jd')
MAX_BODY = 512 * 1024
MAX_TIME_MS = 253402300799999


class InvalidPush(ValueError):
    def __init__(self, reason, position=None, identity=None, diagnostic=None):
        super().__init__(reason)
        self.position = position
        self.identity = identity or {}
        self.diagnostic = diagnostic


class InvalidBatch(InvalidPush):
    def __init__(self, errors):
        super().__init__(str(errors[0]))
        self.errors = errors


@dataclass(frozen=True)
class Item:
    position: int
    scope: str
    appkey: str
    vender_id: str
    created_ms: int
    expires_ms: int
    token: str = field(repr=False)


def json_value(value):
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        raise InvalidPush('JSON 格式无效') from None


# Only emit bounded identifier field names. Arbitrary payload keys can contain credentials.
IDENTIFIER_NAME = re.compile(r'(?:(?:app(?:lication)?|client)[_-]?(?:key|id)|invoke[_-]?id)', re.I | re.ASCII)
JSON_TYPES = {str: 'string', int: 'number', float: 'number', bool: 'boolean',
              list: 'array', dict: 'object', type(None): 'null'}


def appkey_diagnostic(raw, field):
    if field not in raw:
        candidates = [f'{key}({JSON_TYPES[type(value)]})' for key, value in raw.items()
                      if IDENTIFIER_NAME.fullmatch(key)]
        if not candidates:
            return 'appkey 缺失，未识别到应用标识候选字段'
        # Leave room for other invalid field names in the 160-character history column.
        suffix = ' 等' if len(candidates) > 3 else ''
        return 'appkey 缺失，同层字段 ' + '、'.join(candidates[:3]) + suffix
    value = raw[field]
    if not isinstance(value, str):
        return f'{field}({JSON_TYPES[type(value)]})，要求 string'
    if not value:
        reason = '空字符串'
    elif len(value) > 191:
        reason = f'长度 {len(value)} 超过 191'
    elif value.isspace():
        reason = '全为空白'
    elif value != value.strip():
        reason = '首尾含空白'
    else:
        reason = '含不允许的字符'
    return f'{field}(string)，' + reason


def parse_item(raw, position):
    identity = {}
    try:
        if isinstance(raw, str):
            raw = json_value(raw)
        if not isinstance(raw, dict):
            raise InvalidPush('授权条目应为对象')
        invalid_fields = []
        app_field = 'appKey' if 'appKey' in raw else 'appkey'
        conflicting_keys = 'appKey' in raw and 'appkey' in raw and raw['appKey'] != raw['appkey']
        for source, target in [(app_field, 'appkey'), ('venderId', 'vender_id')]:
            value = raw.get(source)
            if target == 'appkey' and conflicting_keys:
                invalid_fields.append(target)
            elif not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,191}', value):
                invalid_fields.append(target if target == 'appkey' else source)
            else:
                identity[target] = value
        if not invalid_fields:
            pair = json.dumps([identity['appkey'], identity['vender_id']]).encode()
            identity['scope'] = hashlib.sha256(pair).hexdigest()
        if re.fullmatch(r'[0-9]{1,15}', str(raw.get('time'))) and int(raw['time']) <= MAX_TIME_MS:
            identity['created_ms'] = int(raw['time'])
        else:
            invalid_fields.append('time')
        if not re.fullmatch(r'[0-9]{1,15}', str(raw.get('expires_in'))):
            invalid_fields.append('expires_in')
        if invalid_fields:
            diagnostic = None
            if 'appkey' in invalid_fields:
                diagnostic = 'appKey 与 appkey 同时存在且值不一致' if conflicting_keys else appkey_diagnostic(raw, app_field)
            raise InvalidPush('缺失或格式无效的字段：' + '、'.join(invalid_fields), diagnostic=diagnostic)
        created, duration = identity['created_ms'], int(raw['expires_in'])
        expires = created + duration * 1000
        if not duration or expires > MAX_TIME_MS:
            raise InvalidPush('授权时间超出范围')
        token = raw.get('token')
        if not isinstance(token, str) or not token.strip() or len(token) > 8192 or not token.isprintable():
            raise InvalidPush('token 缺失或格式无效')
        return Item(position=position, **identity, expires_ms=expires, token=token)
    except InvalidPush as exc:
        raise InvalidPush(str(exc), position, identity, exc.diagnostic) from None


def payload_rows(body, content_type):
    try:
        value = body.decode('utf-8', errors='strict')
        if content_type == 'application/x-www-form-urlencoded':
            fields = parse_qs(value, keep_blank_values=True, max_num_fields=16, errors='strict')
            if len(fields.get('token', [])) != 1:
                raise InvalidPush('表单需要一个 token 字段')
            value = fields['token'][0]
        elif content_type != 'application/json':
            raise InvalidPush('请求编码不受支持')
        payload = json_value(value)
        if isinstance(payload, dict) and set(payload) == {'token'}:
            payload = payload['token']
            if isinstance(payload, str):
                payload = json_value(payload)
        rows = payload if isinstance(payload, list) else [payload]
        if not 1 <= len(rows) <= 256:
            raise InvalidPush('每批应包含 1 至 256 条授权')
        return rows
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, InvalidPush):
            raise
        raise InvalidPush('报文编码无效') from None


def parse_body(body, content_type):
    try:
        rows = payload_rows(body, content_type)
        items, errors = [], []
        for position, row in enumerate(rows, 1):
            try:
                items.append(parse_item(row, position))
            except InvalidPush as exc:
                errors.append(exc)
        if errors:
            raise InvalidBatch(errors)
        return items
    except InvalidPush:
        raise
    except (ValueError, UnicodeError):
        raise InvalidPush('报文编码无效') from None


def apply_item(db, item, cipher):
    # 先争用唯一键，首次创建与并发重推都能锁到同一条记录。
    values = dict(scope=item.scope, appkey=item.appkey, vender_id=item.vender_id,
                  created_ms=-1, expires_ms=0, ciphertext='')
    if db.get_bind().dialect.name == 'sqlite':
        stmt = sqlite_insert(JdAuthorization).values(**values).on_conflict_do_nothing()
    else:
        stmt = mysql_insert(JdAuthorization).values(**values)
        stmt = stmt.on_duplicate_key_update(scope=stmt.inserted.scope)
    db.execute(stmt)
    row = db.scalar(select(JdAuthorization).where(JdAuthorization.scope == item.scope).with_for_update())
    if row.created_ms > item.created_ms:
        return 'stale'
    if row.created_ms == item.created_ms:
        identical = hmac.compare_digest(cipher.decrypt(row.ciphertext.encode()), item.token.encode())
        return 'duplicate' if identical and row.expires_ms == item.expires_ms else 'conflict'
    result = 'created' if row.created_ms == -1 else 'updated'
    row.created_ms = item.created_ms
    row.expires_ms = item.expires_ms
    row.ciphertext = cipher.encrypt(item.token.encode()).decode()
    return result


def token_cipher(secret):
    return Fernet(base64.urlsafe_b64encode(hmac.digest(secret.encode(), b'evolution-jd-token-v1', 'sha256')))


def persist(sessions, items, secret, receipt):
    cipher = token_cipher(secret)
    with sessions.begin() as db:
        # 稳定加锁顺序；同一授权内保留平台发送顺序。
        for item in sorted(items, key=lambda i: i.scope):
            result = apply_item(db, item, cipher)
            db.add(JdPushRecord(**receipt, position=item.position, scope=item.scope, appkey=item.appkey,
                                vender_id=item.vender_id, created_ms=item.created_ms, result=result))


def save_raw_body(sessions, receipt, body):
    with sessions.begin() as db:
        db.add(JdPushBody(**receipt, raw_body=body))


def record_failure(sessions, receipt, error):
    with sessions.begin() as db:
        errors = error.errors if isinstance(error, InvalidBatch) else [error]
        for item in errors:
            reason = f'{item}。{item.diagnostic}' if item.diagnostic else str(item)
            db.add(JdPushRecord(**receipt, **item.identity, position=item.position, result='failed', reason=reason))
    for item in errors:
        if item.diagnostic:
            log.warning('jd_appkey_invalid request_id=%s position=%s reason=%s',
                        receipt['request_id'], item.position, item.diagnostic)


@router.post('/callbacks/jd/token/{key}', include_in_schema=False)
async def receive(key: str, request: Request, settings=Depends(get_settings), runtime=Depends(get_runtime)):
    expected = settings.jd_callback_key.get_secret_value() if settings.jd_callback_key else ''
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', expected) or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(404, '接收地址无效')
    if runtime is None or not settings.session_secret:
        raise HTTPException(503, '数据库或加密配置尚未就绪')
    receipt = dict(request_id=uuid4().hex, received_ms=time.time_ns() // 1_000_000)
    headers = {'X-Request-ID': receipt['request_id'], 'Cache-Control': 'no-store'}
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise InvalidPush('报文大小超出限制')
            body.extend(chunk)
        # 独立提交原文，后续协议校验或授权事务失败仍可核对实际报文。
        await run_in_threadpool(save_raw_body, runtime.sessions, receipt, bytes(body))
        items = parse_body(body, request.headers.get('content-type', '').partition(';')[0].lower().strip())
        await run_in_threadpool(persist, runtime.sessions, items, settings.session_secret.get_secret_value(), receipt)
    except InvalidPush as exc:
        await run_in_threadpool(record_failure, runtime.sessions, receipt, exc)
        return JSONResponse({'code': '1', 'msg': str(exc), 'data': ''}, status_code=400, headers=headers)
    except Exception:
        log.error('京东授权接收失败 request_id=%s', receipt['request_id'])
        return JSONResponse({'code': '1', 'msg': '授权保存失败', 'data': ''}, status_code=503, headers=headers)
    return JSONResponse({'code': '0', 'msg': 'success', 'data': ''}, headers=headers)


def search_identity(stmt, model, term):
    if term:
        stmt = stmt.where(or_(model.appkey.contains(term, autoescape=True),
                              model.vender_id.contains(term, autoescape=True)))
    return stmt


def page_result(db, stmt, page, size):
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = db.scalars(stmt.offset((page - 1) * size).limit(size)).all()
    return rows, {'total': total}


@router.get('/admin/api/jd/authorizations/{scope}/token')
def authorization_token(scope: str, settings=Depends(get_settings), identity=Depends(get_admin_identity),
                        runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        row = db.get(JdAuthorization, scope)
        if row is None:
            raise HTTPException(404, '授权记录不存在')
        if not settings.session_secret:
            raise HTTPException(503, '授权令牌暂时无法读取')
        try:
            token = token_cipher(settings.session_secret.get_secret_value()).decrypt(row.ciphertext.encode()).decode()
        except InvalidToken:
            raise HTTPException(503, '授权令牌暂时无法读取') from None
        return JSONResponse({'data': {'token': token}, 'meta': {}}, headers={'Cache-Control': 'no-store'})


def historical_expiries(db, rows):
    """按请求编号和批内序号读取当次签发信息，只解析本页涉及的原文。"""
    request_ids = {row.request_id for row in rows if row.position is not None}
    if not request_ids:
        return {}
    expires = {}
    for request_id, body in db.execute(select(JdPushBody.request_id, JdPushBody.raw_body)
                                      .where(JdPushBody.request_id.in_(request_ids))):
        # 原文表只保留字节，没有 Content-Type。JSON 和表单的开头可区分。
        content_type = ('application/json' if body.lstrip()[:1] in (b'{', b'[')
                        else 'application/x-www-form-urlencoded')
        try:
            entries = payload_rows(body, content_type)
        except InvalidPush:
            continue
        for position, entry in enumerate(entries, 1):
            if isinstance(entry, str):
                try:
                    entry = json_value(entry)
                except InvalidPush:
                    continue
            if not isinstance(entry, dict):
                continue
            created, duration = str(entry.get('time')), str(entry.get('expires_in'))
            if re.fullmatch(r'[0-9]{1,15}', created) and re.fullmatch(r'[0-9]{1,15}', duration):
                expiry = int(created) + 1000 * int(duration)
                if int(duration) > 0 and expiry <= MAX_TIME_MS:
                    expires[request_id, position] = expiry
    return expires


@router.get('/admin/api/jd/authorizations')
def authorizations(response: Response, search: str = Query('', max_length=191), page: int = Query(1, ge=1, le=1000000), size: int = Query(20, ge=1, le=100),
                   identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    response.headers['Cache-Control'] = 'no-store'
    with runtime.sessions() as db:
        stmt = select(JdAuthorization).order_by(JdAuthorization.created_ms.desc(), JdAuthorization.scope)
        rows, meta = page_result(db, search_identity(stmt, JdAuthorization, search), page, size)
        return {'data': [dict(scope=r.scope, appkey=r.appkey, vender_id=r.vender_id, created_ms=r.created_ms,
                              expires_ms=r.expires_ms, masked_token='••••••••') for r in rows], 'meta': meta}


@router.get('/admin/api/jd/history')
def history(response: Response, search: str = Query('', max_length=191), scope: str | None = Query(None, pattern='^[0-9a-f]{64}$'),
            page: int = Query(1, ge=1, le=1000000), size: int = Query(20, ge=1, le=100),
            identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    response.headers['Cache-Control'] = 'no-store'
    stmt = select(JdPushRecord).order_by(JdPushRecord.id.desc())
    if scope:
        stmt = stmt.where(JdPushRecord.scope == scope)
    with runtime.sessions() as db:
        rows, meta = page_result(db, search_identity(stmt, JdPushRecord, search), page, size)
        expiries = historical_expiries(db, rows)
        return {'data': [dict(id=str(r.id), request_id=r.request_id, position=r.position, appkey=r.appkey,
                              vender_id=r.vender_id, received_ms=r.received_ms, created_ms=r.created_ms,
                              expires_ms=expiries.get((r.request_id, r.position)), result=r.result, reason=r.reason) for r in rows], 'meta': meta}
