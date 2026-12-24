"""组件余量与发货任务的消息投递。"""
from base64 import b64encode
from datetime import datetime, time, timedelta, timezone
import hmac
import json
import logging
from time import time_ns
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
import httpx
from sqlalchemy import or_, select

from app.persistence.models import SystemSetting, WechatMiniProgram, WechatShippingRun
from . import client as upstream

log = logging.getLogger("evolution.wechat.notifications")
WEBHOOK_KEY = "wechat_notification_webhook"
SIGNED_PREFIX = "signed:"
INTERVAL = timedelta(minutes=15)
BEIJING = ZoneInfo("Asia/Shanghai")
DEFAULT_QUOTA_TIME = "10:00"
MAX_QUOTA_ATTEMPTS = 4
COMPONENTS = {"quick": "手机号快速验证组件", "real_time": "手机号实时验证组件"}


def quota_time(app):
    return (app.quota_alerts or {}).get("time", DEFAULT_QUOTA_TIME)


def quota_slot(app, now):
    """按北京时间确定今天的检查点，数据库和 worker 均使用无时区的 UTC 时间。"""
    day = now.replace(tzinfo=timezone.utc).astimezone(BEIJING).date()
    local = datetime.combine(day, time.fromisoformat(quota_time(app)), BEIJING)
    return day, local.astimezone(timezone.utc).replace(tzinfo=None)


def schedule_quota(app, now):
    if app.quick_threshold is None and app.real_time_threshold is None:
        app.quota_check_at = None
        return
    _, slot = quota_slot(app, now)
    app.quota_check_at = slot if now < slot + timedelta(minutes=1) else slot + timedelta(days=1)


def encrypt_webhook(fernet, url, secret):
    if secret is None:
        return fernet.encrypt(url.encode()).decode()
    payload = json.dumps({"url": url, "secret": secret}).encode()
    return SIGNED_PREFIX + fernet.encrypt(payload).decode()


def decrypt_webhook(fernet, ciphertext):
    raw = fernet.decrypt(ciphertext.removeprefix(SIGNED_PREFIX).encode()).decode()
    if not ciphertext.startswith(SIGNED_PREFIX):
        return raw, None
    payload = json.loads(raw)
    return payload["url"], payload["secret"]


def sign_webhook(url, host, body, secret):
    # 钉钉使用毫秒和查询参数，飞书使用秒和 JSON 正文。
    if host == "oapi.dingtalk.com":
        timestamp = str(time_ns() // 1_000_000)
        digest = hmac.digest(secret.encode(), f"{timestamp}\n{secret}".encode(), "sha256")
        return url.copy_merge_params({"timestamp": timestamp, "sign": b64encode(digest).decode()})
    timestamp = str(time_ns() // 1_000_000_000)
    digest = hmac.digest(f"{timestamp}\n{secret}".encode(), b"", "sha256")
    body.update(timestamp=timestamp, sign=b64encode(digest).decode())
    return url


def send_message(ciphertext, settings, text, event_id):
    try:
        raw, secret = decrypt_webhook(upstream.cipher(settings), ciphertext)
        host = upstream.token_url(raw).host
        url, headers, extensions = upstream.pinned_token_url(raw)
        if host in {"qyapi.weixin.qq.com", "oapi.dingtalk.com"}:
            body = {"msgtype": "text", "text": {"content": text}}
        else:
            body = {"msg_type": "text", "content": {"text": text}}
        if secret:
            url = sign_webhook(url, host, body, secret)
        response = upstream._send(httpx.Request(
            "POST", url, headers={**headers, "Idempotency-Key": event_id}, json=body,
            extensions={"timeout": upstream.TIMEOUTS, **extensions},
        ))
        if host in {"qyapi.weixin.qq.com", "oapi.dingtalk.com", "open.feishu.cn", "open.larksuite.com"}:
            receipt = response.json()
            codes = [receipt[k] for k in ("errcode", "code", "StatusCode") if isinstance(receipt, dict) and k in receipt]
            if not codes:
                raise upstream.WechatError("WEBHOOK_INVALID_RECEIPT", "机器人未返回有效回执")
            if any(code not in (0, "0") for code in codes):
                raise upstream.WechatError("WEBHOOK_REJECTED", "接收端拒绝消息")
        log.info("wechat.notification_sent event_id=%s", event_id)
        return True
    except (InvalidToken, ValueError, httpx.HTTPError, upstream.WechatError) as exc:
        log.warning("wechat.notification_failed event_id=%s reason=%s", event_id,
                    exc.code if isinstance(exc, upstream.WechatError) else type(exc).__name__)
        return False


def due_notifications(db, now):
    if not db.get(SystemSetting, WEBHOOK_KEY):
        return []
    quota = select(WechatMiniProgram.appid).where(
        or_(WechatMiniProgram.quick_threshold.is_not(None), WechatMiniProgram.real_time_threshold.is_not(None)),
        or_(WechatMiniProgram.quota_check_at.is_(None), WechatMiniProgram.quota_check_at <= now),
    )
    shipping = select(WechatShippingRun.appid).where(WechatShippingRun.notify_at <= now)
    return list(db.scalars(quota.union(shipping)))


def deliver_notifications(transaction, settings, appid, now):
    with transaction() as db:
        app = db.get(WechatMiniProgram, appid, with_for_update=True)
        days = list(db.scalars(select(WechatShippingRun.business_date).where(
            WechatShippingRun.appid == appid, WechatShippingRun.notify_at <= now,
        ).order_by(WechatShippingRun.business_date)))

    for day in days:
        with transaction() as db:
            run = db.get(WechatShippingRun, (appid, day), with_for_update=True)
            hook = db.get(SystemSetting, WEBHOOK_KEY)
            if run.notify_at is None or run.notify_at > now:
                continue
            event_id = f"shipping:{appid}:{day}"
            if len(run.executions or []) > 1:
                event_id += f":{len(run.executions)}"
            if not hook or now >= run.finished_at + timedelta(days=1):
                log.warning("wechat.notification_expired event_id=%s", event_id)
                run.notify_at = None
                continue
            status = {"succeeded": "完成", "partial": "有异常", "failed": "失败"}[run.status]
            message = (f"{app.name} · 自动发货{status}\n{day}（北京时间）\n"
                       f"处理 {run.processed} 单，成功 {run.succeeded} 单，"
                       f"失败 {run.failed} 单，待核实 {run.unconfirmed} 单。")
            run.notify_at = None if send_message(hook.value, settings, message, event_id) else now + INTERVAL

    _check_quota(transaction, settings, appid, now)


def _check_quota(transaction, settings, appid, now):
    with transaction() as db:
        app = db.get(WechatMiniProgram, appid, with_for_update=True)
        if (app.quota_check_at and now < app.quota_check_at) or not db.get(SystemSetting, WEBHOOK_KEY):
            return
        if app.quick_threshold is None and app.real_time_threshold is None:
            return
        day, slot = quota_slot(app, now)
        if now < slot:
            # 兼容旧版按 15 分钟轮询留下的检查时间，以及跨日恢复。
            app.quota_check_at = slot
            return
        tomorrow = slot + timedelta(days=1)
        retry_at = now + INTERVAL
        if retry_at.replace(tzinfo=timezone.utc).astimezone(BEIJING).date() != day:
            retry_at = tomorrow
        app.quota_check_at = retry_at
        day_key = day.isoformat()

    for key in COMPONENTS:
        threshold = getattr(app, key + "_threshold")
        if threshold is not None:
            _check_component(transaction, settings, app, key, threshold, day_key, now)

    with transaction() as db:
        current = db.get(WechatMiniProgram, appid, with_for_update=True)
        if current.quota_check_at != retry_at:
            return
        alerts = current.quota_alerts or {}
        if all(alerts.get(key, {}).get("day") == day_key and alerts[key].get("done")
               for key in COMPONENTS if getattr(current, key + "_threshold") is not None):
            current.quota_check_at = tomorrow


def _check_component(transaction, settings, app, key, threshold, day, now):
    event_id = f"quota:{app.appid}:{key}:{day}"
    with transaction() as db:
        current = db.get(WechatMiniProgram, app.appid, with_for_update=True)
        if (getattr(current, key + "_threshold") != threshold or quota_time(current) != quota_time(app)
                or not db.get(SystemSetting, WEBHOOK_KEY)):
            return
        alerts = current.quota_alerts or {}
        alert = alerts.get(key, {})
        if alert.get("day") != day:
            alert = {"day": day, "threshold": threshold, "attempts": []}
        if alert.get("done"):
            return
        attempts = alert["attempts"]
        if len(attempts) >= MAX_QUOTA_ATTEMPTS:
            current.quota_alerts = {**alerts, key: {**alert, "done": True}}
            return
        attempt = {"at": now.isoformat() + "Z", "threshold": threshold, "time": quota_time(app)}
        alert = {**alert, "attempts": [*attempts, attempt]}
        current.quota_alerts = {**alerts, key: alert}

    try:
        client = upstream.client_for(app, settings, event_id)
        remaining = client.remaining(key)
        outcome = {"remaining": str(remaining)}
        done = remaining >= threshold
    except upstream.WechatError as exc:
        log.warning("wechat.quota_check_failed event_id=%s reason=%s", event_id, exc.code)
        outcome = {"error": exc.code}
        done = False

    # 重试前复查是否仍在低位，同一事件始终使用首次低余量读数。
    if not done and "remaining" in outcome and "remaining" not in alert:
        with transaction() as db:
            current = db.get(WechatMiniProgram, app.appid, with_for_update=True)
            if (current.quota_alerts or {}).get(key) != alert:
                return
            alert = {**alert, "remaining": outcome["remaining"]}
            current.quota_alerts = {**current.quota_alerts, key: alert}

    with transaction() as db:
        current = db.get(WechatMiniProgram, app.appid, with_for_update=True)
        hook = db.get(SystemSetting, WEBHOOK_KEY)
        if (not hook or getattr(current, key + "_threshold") != threshold
                or quota_time(current) != quota_time(app) or (current.quota_alerts or {}).get(key) != alert):
            return
        if not done and "remaining" in outcome:
            message = (f"{current.name} · {COMPONENTS[key]}余量提醒\n"
                       f"检测到剩余 {alert['remaining']} 次，低于提醒阈值 {threshold} 次。")
            done = send_message(hook.value, settings, message, event_id)
            outcome["sent"] = done
        if not done and len(alert["attempts"]) == MAX_QUOTA_ATTEMPTS:
            log.error("wechat.quota_retries_exhausted event_id=%s", event_id)
            done = True
        result = {**alert, "done": done, "attempts": [*attempts, {**attempt, **outcome}]}
        current.quota_alerts = {**current.quota_alerts, key: result}
