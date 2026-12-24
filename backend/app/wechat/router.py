"""管理员登记、小程序设置和用量看板。"""
from datetime import date, datetime, time as time_type, timezone
import logging
from time import monotonic
from typing import Annotated, Generic, Literal, TypeVar
from uuid import uuid4

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.dependencies import get_admin_identity, get_runtime, require_admin_write
from app.persistence.models import ChangeLog, SystemSetting, WechatApiCall, WechatMiniProgram, WechatShippingRun

from .client import WechatClient, WechatError, cipher, client_for, decrypt_credentials, encrypt_credentials, pinned_token_url, token_url, utcnow
from .notifications import (
    COMPONENTS, DEFAULT_QUOTA_TIME, SIGNED_PREFIX, WEBHOOK_KEY, decrypt_webhook,
    encrypt_webhook, quota_time, schedule_quota,
)
from .shipping_retry import failure_reason, manual_scope, queue_retry, retry_count

log = logging.getLogger("uvicorn.error.evolution.wechat")
PREFIX = "/admin/api/wechat/miniprograms"
router = APIRouter(prefix=PREFIX, tags=["微信小程序"])
AppID = Annotated[str, StringConstraints(pattern=r"^wx[0-9a-f]{16}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ClockTime = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
T = TypeVar("T")


class Envelope(BaseModel, Generic[T]):
    data: T
    meta: dict = Field(default_factory=dict)


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class UpdateUrlCredential(StrictInput):
    mode: Literal["url"]
    url: SecretStr | None = Field(default=None, description="完整 HTTPS 地址，省略时沿用已配置的地址")
    bearer_token: SecretStr | None = Field(default=None, description="省略时保留，传 null 时移除")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value is None:
            raise ValueError("请输入完整的 HTTPS 地址")
        raw = value.get_secret_value()
        if len(raw) > 2048:
            raise ValueError("地址过长")
        try:
            token_url(raw)
        except (httpx.InvalidURL, ValueError):
            raise ValueError("请输入有效的 HTTPS 地址") from None
        return value

    @field_validator("bearer_token")
    @classmethod
    def validate_bearer(cls, value):
        if value is not None:
            raw = value.get_secret_value()
            if not 1 <= len(raw) <= 2048 or not all(33 <= ord(char) <= 126 for char in raw):
                raise ValueError("Bearer Token 格式无效")
        return value


class UrlCredential(UpdateUrlCredential):
    url: SecretStr


class SecretCredential(StrictInput):
    mode: Literal["secret"]
    app_secret: SecretStr

    @field_validator("app_secret")
    @classmethod
    def validate_secret(cls, value):
        raw = value.get_secret_value()
        if not 1 <= len(raw) <= 256 or not all(33 <= ord(char) <= 126 for char in raw):
            raise ValueError("请输入完整的 AppSecret")
        return value


class ShippingConfig(StrictInput):
    time: ClockTime
    item_description: Name


class OrderConfig(StrictInput):
    shipping: ShippingConfig | None = None


Threshold = Annotated[int, Field(strict=True, ge=1, le=4294967295)]


class NotificationRules(StrictInput):
    quick: Threshold | None = None
    real_time: Threshold | None = None
    time: ClockTime = Field(default=DEFAULT_QUOTA_TIME, description="每日余量通知时间，北京时间 HH:mm，省略时保留原配置")


class WebhookConfig(StrictInput):
    url: SecretStr | None = Field(default=None, description="公网 HTTPS Webhook 地址，省略时沿用当前地址，传 null 清除")
    signing_secret: SecretStr | None = Field(default=None, description="机器人签名密钥，传 null 关闭签名校验")

    @field_validator("signing_secret")
    @classmethod
    def validate_signing_secret(cls, value):
        if value is not None:
            raw = value.get_secret_value()
            if not 1 <= len(raw) <= 512 or any(c.isspace() or not c.isprintable() for c in raw):
                raise ValueError("请填写有效的签名密钥")
        return value

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value is not None:
            raw = value.get_secret_value()
            if len(raw) > 2048:
                raise ValueError("地址过长")
            try:
                token_url(raw)
            except (ValueError, httpx.InvalidURL):
                raise ValueError("请输入有效的 HTTPS 地址") from None
        return value


class WebhookStatus(BaseModel):
    configured: bool
    signature_enabled: bool = False


class Register(StrictInput):
    appid: AppID
    name: Name
    credential: Annotated[UrlCredential | SecretCredential, Field(discriminator="mode")]
    orders: OrderConfig | None = None
    notifications: NotificationRules | None = None


class UpdateOrders(StrictInput):
    orders: OrderConfig | None


class UpdateSettings(StrictInput):
    name: Name | None = None
    credential: Annotated[UpdateUrlCredential | SecretCredential, Field(discriminator="mode")] | None = None
    orders: OrderConfig | None = Field(default=None, description="省略时保留，传 null 时关闭订单发货")
    notifications: NotificationRules | None = Field(default=None, description="按组件更新，阈值为 null 关闭该组件通知")


class MiniProgram(BaseModel):
    appid: str
    name: str
    orders: OrderConfig | None


class CredentialPreview(BaseModel):
    mode: Literal["url", "secret"]
    masked_url: str | None = None
    masked_bearer_token: str | None = None


class MiniProgramSettings(MiniProgram):
    credential: CredentialPreview
    notifications: NotificationRules


class Metric(BaseModel, Generic[T]):
    value: T | None = None
    error: str | None = None


class Overview(BaseModel):
    checked_at: datetime
    connected: bool
    quick: Metric[str]
    real_time: Metric[str]
    pending: Metric[int] | None


class ShippingRun(BaseModel):
    business_date: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    processed: int
    succeeded: int
    failed: int
    unconfirmed: int
    error_code: str | None
    failure_reason: str | None
    retry_at: datetime | None
    retry_kind: Literal["manual", "auto"] | None
    retry_count: int
    retry_scope: Literal["pending", "recorded"] | None
    revision: int


class RetryShipping(StrictInput):
    revision: int = Field(strict=True, ge=0, description="任务记录当前修订号，防止重复提交")


def _api_error(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def _upstream_message(exc):
    return exc.message if exc.upstream_code is None else f"{exc.message}（{exc.upstream_code}）"


def _app(db, appid, *, lock=False):
    app = db.get(WechatMiniProgram, appid, with_for_update=lock)
    if app is None:
        raise _api_error(404, "WECHAT_APP_NOT_FOUND", "小程序未登记")
    return app


def _view(app):
    orders = None
    if app.is_orders_enabled:
        shipping = None
        if app.shipping_time is not None:
            shipping = ShippingConfig(time=app.shipping_time.strftime("%H:%M"), item_description=app.item_description)
        orders = OrderConfig(shipping=shipping)
    return MiniProgram(appid=app.appid, name=app.name, orders=orders)


def _read_credentials(settings, app):
    try:
        return decrypt_credentials(settings, app)
    except WechatError as exc:
        raise _api_error(503, exc.code, exc.message) from None


def _validated_ciphertext(settings, appid, mode, credentials, request_id):
    try:
        encrypted = encrypt_credentials(settings, appid, credentials)
        WechatClient(appid, mode, credentials, request_id).access_token()
        return encrypted
    except WechatError as exc:
        raise _api_error(503 if exc.code == "WECHAT_CREDENTIAL_KEY_INVALID" else 502,
                         exc.code, _upstream_message(exc)) from None


def _updated_credentials(update, current):
    if isinstance(update, SecretCredential):
        return {"app_secret": update.app_secret.get_secret_value()}
    raw_url = update.url.get_secret_value() if update.url else current.get("url")
    if not raw_url:
        raise _api_error(422, "WECHAT_TOKEN_URL_REQUIRED", "请填写完整的取令牌地址")
    credentials = {"url": raw_url}
    if update.bearer_token is not None:
        credentials["bearer_token"] = update.bearer_token.get_secret_value()
    elif "bearer_token" not in update.model_fields_set and current.get("bearer_token"):
        previous, updated = token_url(current["url"]), token_url(raw_url)
        if previous.netloc != updated.netloc:
            raise _api_error(422, "WECHAT_BEARER_CONFIRMATION_REQUIRED",
                             "取令牌地址的域名或端口已更改，请重新填写或移除 Bearer Token")
        credentials["bearer_token"] = current["bearer_token"]
    return credentials


def _apply_orders(app, orders):
    shipping = orders.shipping if orders else None
    app.is_orders_enabled = orders is not None
    app.shipping_time = time_type.fromisoformat(shipping.time) if shipping else None
    app.item_description = shipping.item_description if shipping else None
    app.schedule_updated_at = utcnow()


def _rules(app):
    return NotificationRules(quick=app.quick_threshold, real_time=app.real_time_threshold, time=quota_time(app))


def _apply_rules(app, rules):
    if rules is None:
        return
    before = _rules(app)
    for key in COMPONENTS.keys() & rules.model_fields_set:
        setattr(app, key + "_threshold", getattr(rules, key))
    if "time" in rules.model_fields_set and rules.time != before.time:
        app.quota_alerts = {**(app.quota_alerts or {}), "time": rules.time}
    if _rules(app) != before:
        schedule_quota(app, utcnow())


def _change(db, app, identity, before, after):
    db.add(ChangeLog(
        object_type="wechat_miniprogram", object_id=app.appid, object_name=app.name,
        source="admin", actor=f"admin:{identity.open_id}", committed_at=utcnow(),
        before_data=before, after_data=after,
    ))


def _reader(request: Request, identity=Depends(get_admin_identity)):
    request.state.wechat_actor = identity.open_id
    return identity


def _writer(request: Request, authorization=Depends(require_admin_write)):
    identity, _ = authorization
    request.state.wechat_actor = identity.open_id
    return identity


async def audit_request(request: Request, call_next):
    path = request.url.path
    if path != PREFIX and not path.startswith(PREFIX + "/"):
        return await call_next(request)
    request.state.wechat_request_id = str(uuid4())
    started = monotonic()
    started_at = utcnow()
    status = 500
    try:
        response: Response = await call_next(request)
        status = response.status_code
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = request.state.wechat_request_id
        return response
    finally:
        # 路由模板、结果和耗时足以关联实际调用。省略查询串及全部报文。
        action = getattr(request.scope.get("route"), "operation_id", None) or "unmatched"
        appid = getattr(request.state, "wechat_target", None) or request.path_params.get("appid")
        actor = getattr(request.state, "wechat_actor", None)
        log.info("wechat.request request_id=%s action=%s actor=%r appid=%r method=%s status=%d duration_ms=%d",
                 request.state.wechat_request_id, action, actor, appid, request.method, status, (monotonic() - started) * 1000)
        runtime = get_runtime()
        if runtime is not None:
            try:
                with runtime.sessions.begin() as db:
                    db.add(WechatApiCall(
                        id=str(uuid4()), request_id=request.state.wechat_request_id,
                        appid=appid, actor_id=actor, action=action, method=request.method,
                        route=path, status_code=status, outcome="responded" if status < 500 else "failed",
                        started_at=started_at,
                        finished_at=utcnow(),
                    ))
            except Exception:
                log.exception("wechat.audit_persist_failed request_id=%s", request.state.wechat_request_id)


@router.get("", response_model=Envelope[list[MiniProgram]], operation_id="wechat_app_list")
def list_apps(identity=Depends(_reader), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        apps = list(db.scalars(select(WechatMiniProgram).order_by(WechatMiniProgram.name, WechatMiniProgram.appid)))
        return Envelope(data=[_view(app) for app in apps])


def _webhook_status(row):
    return WebhookStatus(configured=row is not None, signature_enabled=bool(row and row.value.startswith(SIGNED_PREFIX)))


@router.get("/notification-webhook", response_model=Envelope[WebhookStatus], operation_id="wechat_webhook_read")
def read_webhook(identity=Depends(_reader), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        return Envelope(data=_webhook_status(db.get(SystemSetting, WEBHOOK_KEY)))


@router.put("/notification-webhook", response_model=Envelope[WebhookStatus], operation_id="wechat_webhook_update")
def update_webhook(body: WebhookConfig, identity=Depends(_writer), runtime=Depends(get_runtime),
                   settings=Depends(get_settings)):
    clear = "url" in body.model_fields_set and body.url is None
    if not body.model_fields_set or (clear and body.signing_secret is not None):
        raise _api_error(422, "WECHAT_WEBHOOK_INVALID", "请检查 Webhook 地址和签名设置")
    raw = body.url.get_secret_value() if body.url else None
    if raw:
        try:
            pinned_token_url(raw)
        except WechatError:
            raise _api_error(422, "WECHAT_WEBHOOK_NETWORK", "Webhook 域名须能解析到公网地址") from None
    with runtime.sessions.begin() as db:
        db.get(SystemSetting, "task_queue_lock", with_for_update=True)
        row = db.get(SystemSetting, WEBHOOK_KEY, with_for_update=True)
        previous = _webhook_status(row)
        if clear:
            if not row:
                return Envelope(data=previous)
            db.delete(row)
            db.execute(update(WechatShippingRun).where(WechatShippingRun.notify_at.is_not(None)).values(notify_at=None))
            result = WebhookStatus(configured=False)
        else:
            try:
                fernet = cipher(settings)
            except WechatError as exc:
                raise _api_error(503, exc.code, exc.message) from None
            old_url, old_secret = None, None
            if row:
                try:
                    old_url, old_secret = decrypt_webhook(fernet, row.value)
                except InvalidToken:
                    if not raw:
                        raise _api_error(409, "WECHAT_WEBHOOK_UNAVAILABLE", "无法读取原配置，请重新填写地址和签名设置") from None
            url = raw or old_url
            if not url:
                raise _api_error(422, "WECHAT_WEBHOOK_REQUIRED", "请先填写 Webhook 地址")
            if previous.signature_enabled and "signing_secret" not in body.model_fields_set and url != old_url:
                raise _api_error(422, "WECHAT_WEBHOOK_SECRET_REQUIRED", "更换地址时请重新填写签名密钥或关闭签名校验")
            secret = old_secret
            if "signing_secret" in body.model_fields_set:
                secret = body.signing_secret.get_secret_value() if body.signing_secret else None
            if secret and token_url(url).host == "qyapi.weixin.qq.com":
                raise _api_error(422, "WECHAT_WEBHOOK_SIGNATURE_UNSUPPORTED", "企业微信机器人使用地址中的 key，请关闭签名校验")
            if (url, secret) == (old_url, old_secret):
                return Envelope(data=previous)
            encrypted = encrypt_webhook(fernet, url, secret)
            if row:
                row.value = encrypted
            else:
                db.add(SystemSetting(setting_key=WEBHOOK_KEY, value=encrypted))
            result = WebhookStatus(configured=True, signature_enabled=secret is not None)
            if url != old_url:
                now = utcnow()
                for app in db.scalars(select(WechatMiniProgram).where(
                    WechatMiniProgram.quick_threshold.is_not(None) | WechatMiniProgram.real_time_threshold.is_not(None)
                ).with_for_update()):
                    schedule_quota(app, now)
        db.add(ChangeLog(object_type="wechat_notification", object_id=WEBHOOK_KEY, object_name="小程序通知 Webhook",
                         source="admin", actor=f"admin:{identity.open_id}", committed_at=utcnow(),
                         before_data=previous.model_dump(), after_data=result.model_dump()))
    return Envelope(data=result)


@router.post("", status_code=201, response_model=Envelope[MiniProgram], operation_id="wechat_app_create")
def register(body: Register, request: Request, identity=Depends(_writer), runtime=Depends(get_runtime),
             settings=Depends(get_settings)):
    request.state.wechat_target = body.appid
    with runtime.sessions() as db:
        if db.get(WechatMiniProgram, body.appid):
            raise _api_error(409, "WECHAT_APP_EXISTS", "该 AppID 已登记")
    mode = body.credential.mode
    if isinstance(body.credential, UrlCredential):
        credentials = {"url": body.credential.url.get_secret_value()}
        if body.credential.bearer_token:
            credentials["bearer_token"] = body.credential.bearer_token.get_secret_value()
    else:
        credentials = {"app_secret": body.credential.app_secret.get_secret_value()}
    encrypted = _validated_ciphertext(settings, body.appid, mode, credentials, request.state.wechat_request_id)

    app = WechatMiniProgram(appid=body.appid, name=body.name, token_mode=mode, credential_ciphertext=encrypted)
    _apply_orders(app, body.orders)
    _apply_rules(app, body.notifications)
    result = _view(app)
    try:
        with runtime.sessions.begin() as db:
            db.add(app)
            db.flush()
            _change(db, app, identity, None, {**result.model_dump(), "token_mode": mode, "notifications": _rules(app).model_dump()})
    except IntegrityError:
        with runtime.sessions() as db:
            if db.get(WechatMiniProgram, body.appid):
                raise _api_error(409, "WECHAT_APP_EXISTS", "该 AppID 已登记") from None
        raise
    return Envelope(data=result)


@router.get("/{appid}/settings", response_model=Envelope[MiniProgramSettings], operation_id="wechat_settings_read")
def read_settings(appid: AppID, identity=Depends(_reader), runtime=Depends(get_runtime),
                  settings=Depends(get_settings)):
    with runtime.sessions() as db:
        app = _app(db, appid)
        preview = CredentialPreview(mode=app.token_mode)
        if app.token_mode == "url":
            credentials = _read_credentials(settings, app)
            url = token_url(credentials["url"])
            path = url.path.lstrip("/")
            suffix = path[-4:] if len(path) > 4 else ""
            preview.masked_url = f"https://{url.netloc.decode('ascii')}/****{suffix}"
            if bearer := credentials.get("bearer_token"):
                preview.masked_bearer_token = f"{bearer[:4]}****{bearer[-4:]}" if len(bearer) > 8 else "****"
        return Envelope(data=MiniProgramSettings(**_view(app).model_dump(), credential=preview, notifications=_rules(app)))


@router.patch("/{appid}/settings", response_model=Envelope[MiniProgram], operation_id="wechat_settings_update")
def update_settings(appid: AppID, body: UpdateSettings, request: Request, identity=Depends(_writer),
                    runtime=Depends(get_runtime), settings=Depends(get_settings)):
    encrypted = None
    if body.credential is not None:
        with runtime.sessions() as db:
            snapshot = _app(db, appid)
            current = _read_credentials(settings, snapshot)
        credential = body.credential
        credentials = _updated_credentials(credential, current)
        if (credential.mode, credentials) != (snapshot.token_mode, current):
            encrypted = _validated_ciphertext(settings, appid, credential.mode, credentials,
                                              request.state.wechat_request_id)

    with runtime.sessions.begin() as db:
        app = _app(db, appid, lock=True)
        before = _view(app)
        previous_mode = app.token_mode
        previous_rules = _rules(app)
        if body.credential is not None and app.credential_ciphertext != snapshot.credential_ciphertext:
            raise _api_error(409, "WECHAT_SETTINGS_CHANGED", "凭据已被更新，请重新打开设置后再试")
        if encrypted is not None:
            app.token_mode = body.credential.mode
            app.credential_ciphertext = encrypted
        if body.name is not None:
            app.name = body.name
        if "orders" in body.model_fields_set and before.orders != body.orders:
            _apply_orders(app, body.orders)
        _apply_rules(app, body.notifications)
        result = _view(app)
        if result != before or encrypted is not None or previous_rules != _rules(app):
            _change(db, app, identity, {**before.model_dump(), "token_mode": previous_mode, "notifications": previous_rules.model_dump()},
                    {**result.model_dump(), "token_mode": app.token_mode, "credential_updated": encrypted is not None,
                     "notifications": _rules(app).model_dump()})
    return Envelope(data=result)


@router.put("/{appid}/orders", response_model=Envelope[MiniProgram], operation_id="wechat_order_settings")
def update_orders(appid: AppID, body: UpdateOrders, identity=Depends(_writer), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        app = _app(db, appid, lock=True)
        before = _view(app)
        if before.orders == body.orders:
            return Envelope(data=before)
        _apply_orders(app, body.orders)
        result = _view(app)
        _change(db, app, identity, before.model_dump(), result.model_dump())
    return Envelope(data=result)


@router.get("/{appid}/overview", response_model=Envelope[Overview], operation_id="wechat_overview")
def overview(appid: AppID, request: Request, identity=Depends(_reader), runtime=Depends(get_runtime),
             settings=Depends(get_settings)):
    with runtime.sessions() as db:
        app = _app(db, appid)
    try:
        client = client_for(app, settings, request.state.wechat_request_id)
        client.access_token()
    except WechatError as exc:
        message = _upstream_message(exc)
        result = Overview(checked_at=datetime.now(timezone.utc), connected=False,
                          quick=Metric[str](error=message), real_time=Metric[str](error=message),
                          pending=Metric[int](error=message) if app.is_orders_enabled else None)
    else:
        quick = _metric(lambda: str(client.remaining("quick")))
        real_time = _metric(lambda: str(client.remaining("real_time")))
        pending = _metric(lambda: len(client.pending_orders())) if app.is_orders_enabled else None
        connected = any(metric is not None and metric["value"] is not None for metric in (quick, real_time, pending))
        result = Overview(checked_at=datetime.now(timezone.utc), connected=connected,
                          quick=quick, real_time=real_time, pending=pending)
    return Envelope(data=result)


def _metric(read):
    try:
        return {"value": read(), "error": None}
    except WechatError as exc:
        return {"value": None, "error": _upstream_message(exc)}


def _shipping_view(app, run, now):
    return ShippingRun(
        business_date=run.business_date.isoformat(), started_at=run.started_at.replace(tzinfo=timezone.utc),
        finished_at=run.finished_at.replace(tzinfo=timezone.utc) if run.finished_at else None,
        status=run.status, processed=run.processed, succeeded=run.succeeded,
        failed=run.failed, unconfirmed=run.unconfirmed, error_code=run.error_code,
        failure_reason=failure_reason(run), retry_count=retry_count(run),
        retry_at=run.retry_at.replace(tzinfo=timezone.utc) if run.retry_at else None,
        retry_kind=run.executions[-1]["kind"] if run.retry_at else None,
        retry_scope=manual_scope(app, run, now), revision=len(run.executions or []),
    )


@router.post("/{appid}/shipping-runs/{business_date}/retry", status_code=202,
             response_model=Envelope[ShippingRun], operation_id="wechat_shipping_retry")
def retry_shipping(appid: AppID, business_date: date, body: RetryShipping, request: Request,
                   identity=Depends(_writer), runtime=Depends(get_runtime)):
    with runtime.sessions.begin() as db:
        app = _app(db, appid, lock=True)
        run = db.get(WechatShippingRun, (appid, business_date), with_for_update=True)
        if run is None:
            raise _api_error(404, "WECHAT_RUN_NOT_FOUND", "发货任务不存在")
        now = utcnow()
        scope = manual_scope(app, run, now)
        if not scope or body.revision != len(run.executions or []):
            raise _api_error(409, "WECHAT_RETRY_CONFLICT", "当前任务无法重新执行，请刷新后核对任务状态和发货设置")
        queue_retry(run, app, now, "manual", scope, request_id=request.state.wechat_request_id)
        _change(db, app, identity, {"business_date": str(business_date), "revision": body.revision},
                {"action": "wechat_shipping_retry", "business_date": str(business_date),
                 "scope": scope, "request_id": request.state.wechat_request_id})
        return Envelope(data=_shipping_view(app, run, now))


@router.get("/{appid}/shipping-runs", response_model=Envelope[list[ShippingRun]], operation_id="wechat_shipping_history")
def history(appid: AppID, page: Annotated[int, Query(ge=1, le=10000)] = 1,
            order_by: Literal["started_at", "finished_at"] = "started_at",
            sort: Literal["asc", "desc"] = "desc",
            identity=Depends(_reader), runtime=Depends(get_runtime)):
    page_size = 10
    with runtime.sessions() as db:
        app = _app(db, appid)
        query = select(WechatShippingRun).where(WechatShippingRun.appid == appid)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        column = WechatShippingRun.started_at if order_by == "started_at" else WechatShippingRun.finished_at
        direction = column.asc() if sort == "asc" else column.desc()
        runs = list(db.scalars(query.order_by(column.is_(None), direction, WechatShippingRun.business_date.desc())
                               .offset((page - 1) * page_size).limit(page_size)))
        now = utcnow()
        records = [_shipping_view(app, run, now) for run in runs]
        return Envelope(data=records, meta={"total": total, "page_size": page_size})
