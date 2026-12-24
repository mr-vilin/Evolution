"""一条业务日期记录保留多轮结果。重试计划必须随本轮结果一起提交。"""
from datetime import timedelta, timezone

from .client import INVALID_TOKEN
from .notifications import BEIJING

MAX_RETRIES = 3
RETRY_DELAY = timedelta(minutes=15)


def local_day(now):
    return now.replace(tzinfo=timezone.utc).astimezone(BEIJING).date()


def failure_reason(run):
    if run.status in {"running", "succeeded"}:
        return None
    for entry in reversed(run.executions or []):
        if entry.get("finished_at") and entry.get("reason"):
            return entry["reason"]
    messages = {
        "WECHAT_API_REJECTED": "微信拒绝请求，历史记录未保存微信错误码",
        "WECHAT_CREDENTIAL_KEY_INVALID": "服务端凭据加密密钥未配置或格式无效",
        "WECHAT_CREDENTIAL_UNAVAILABLE": "无法读取小程序凭据",
        "WECHAT_WORKER_INTERRUPTED": "发货服务中断",
        "WECHAT_SCHEDULE_CHANGED": "发货计划已变更",
        "WECHAT_NETWORK_ERROR": "微信接口网络异常或超时",
    }
    return messages.get(run.error_code) or run.error_code or (
        "存在待核实订单" if run.unconfirmed else "历史记录未保存逐单失败原因")


def error_reason(stage, exc):
    if exc.upstream_code in INVALID_TOKEN:
        return f"{stage}：微信令牌无效或已过期（{exc.upstream_code}）"
    suffix = f"（{exc.upstream_code}）" if exc.upstream_code is not None else ""
    return f"{stage}：{exc.message}{suffix}"


def retry_count(run):
    return sum(item["kind"] == "auto" and "started_at" in item for item in run.executions or [])


def manual_scope(app, run, now):
    if not app.is_orders_enabled or app.shipping_time is None or run.status not in {"failed", "partial"}:
        return None
    if run.retry_at and run.executions[-1]["kind"] == "manual":
        return None
    if run.failed or run.unconfirmed:
        return "recorded"
    if run.business_date == local_day(now) and not run.processed:
        return "pending"
    return None


def snapshot(run):
    return dict(status=run.status, processed=run.processed, succeeded=run.succeeded,
                failed=run.failed, unconfirmed=run.unconfirmed, error_code=run.error_code)


def queue_retry(run, app, when, kind, scope, *, request_id=None):
    entries = list(run.executions or [])
    if not entries:
        entries.append(dict(kind="legacy", started_at=run.started_at.isoformat(),
                            finished_at=run.finished_at.isoformat() if run.finished_at else None,
                            reason=failure_reason(run), **snapshot(run)))
    if run.retry_at:
        entries[-1] = {**entries[-1], "cancelled": "manual_override"}
    entries.append(dict(kind=kind, scope=scope, scheduled_at=when.isoformat(),
                        schedule_version=app.schedule_updated_at.isoformat(), request_id=request_id))
    run.executions = entries
    run.retry_at = when
    run.notify_at = None
