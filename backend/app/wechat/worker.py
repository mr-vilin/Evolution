"""每天按北京时间上报待发货订单。"""
from contextlib import contextmanager
from datetime import datetime, time as time_type, timedelta, timezone
import logging
import signal
from threading import Event

from sqlalchemy import exists, select, text
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.dependencies import get_runtime
from app.persistence.models import DatasetState, SystemSetting, WechatMiniProgram, WechatShippingAttempt, WechatShippingRun

from .client import WechatError, client_for, utcnow
from .notifications import BEIJING, WEBHOOK_KEY, deliver_notifications, due_notifications
from .shipping_retry import MAX_RETRIES, RETRY_DELAY, error_reason, local_day, queue_retry, retry_count, snapshot

log = logging.getLogger("evolution.wechat.shipping")


@contextmanager
def exclusive_run(sessions, appid):
    engine = sessions.kw["bind"]
    if engine.dialect.name != "mysql":
        yield sessions.begin
        return
    name = f"evolution:wechat:shipping:{appid}"
    with engine.connect() as connection:
        acquired = connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": name})
        connection.commit()
        if acquired != 1:
            yield None
            return
        # Keep writes on the lock-holding connection. Never resume work on a replacement connection.
        @contextmanager
        def transaction():
            with sessionmaker(connection, expire_on_commit=False).begin() as db:
                owner = db.scalar(text("SELECT IS_USED_LOCK(:name)"), {"name": name})
                if owner != connection_id:
                    raise RuntimeError("WECHAT_SHIPPING_LOCK_LOST")
                yield db

        try:
            connection_id = connection.scalar(text("SELECT CONNECTION_ID()"))
            connection.commit()
            yield transaction
        finally:
            try:
                released = connection.scalar(text("SELECT RELEASE_LOCK(:name)"), {"name": name})
                connection.commit()
                if released != 1:
                    connection.invalidate()
            except BaseException:
                connection.invalidate()
                raise


def due_at(now, app):
    if not app.is_orders_enabled or app.shipping_time is None:
        return None
    if isinstance(app.shipping_time, time_type):
        hour, minute = app.shipping_time.hour, app.shipping_time.minute
    else:
        hour, minute = map(int, app.shipping_time.split(":"))
    local = now.replace(tzinfo=timezone.utc).astimezone(BEIJING)
    slot = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    utc_slot = slot.astimezone(timezone.utc).replace(tzinfo=None)
    if app.schedule_updated_at < utc_slot + timedelta(minutes=1) and utc_slot <= now:
        return slot.date()
    return None


class ShippingWorker:
    def __init__(self, sessions, settings, *, now=utcnow):
        self.sessions = sessions
        self.settings = settings
        self.now = now

    def run_once(self, stop=None):
        now = self.now()
        day = local_day(now)
        with self.sessions() as db:
            state = db.get(DatasetState, 1)
            if state is None or state.initialization_status != "complete":
                return
            recorded_today = exists().where(
                WechatShippingRun.appid == WechatMiniProgram.appid, WechatShippingRun.business_date == day,
            )
            resumable_today = exists().where(
                WechatShippingRun.appid == WechatMiniProgram.appid,
                WechatShippingRun.business_date == day,
                WechatShippingRun.status == "interrupted",
                WechatShippingRun.error_code == "WECHAT_WORKER_INTERRUPTED",
            )
            interrupted = exists().where(
                WechatShippingRun.appid == WechatMiniProgram.appid, WechatShippingRun.status == "running",
            )
            apps = list(db.scalars(select(WechatMiniProgram).where(
                (WechatMiniProgram.shipping_time.is_not(None) & (~recorded_today | resumable_today)) | interrupted
            ).order_by(WechatMiniProgram.shipping_time, WechatMiniProgram.appid)))
            candidates = [(app.appid, due_at(now, app)) for app in apps]
            candidates.extend(db.execute(select(WechatShippingRun.appid, WechatShippingRun.business_date)
                                         .where(WechatShippingRun.retry_at <= now)
                                         .order_by(WechatShippingRun.retry_at)).all())
        for appid, business_date in dict.fromkeys(candidates):
            if stop is not None and stop.is_set():
                return
            try:
                with exclusive_run(self.sessions, appid) as transaction:
                    if transaction is not None:
                        self._run_app(transaction, appid, business_date, stop)
            except Exception as exc:
                log.error("wechat.shipping_storage_error appid=%s error_type=%s", appid, type(exc).__name__)

        with self.sessions() as db:
            pending = due_notifications(db, self.now())
        for appid in pending:
            if stop is not None and stop.is_set():
                return
            try:
                with exclusive_run(self.sessions, appid) as transaction:
                    if transaction is not None:
                        deliver_notifications(transaction, self.settings, appid, self.now())
            except Exception as exc:
                log.error("wechat.notification_worker_error appid=%s error_type=%s", appid, type(exc).__name__)

    def _run_app(self, transaction, appid, day, stop):
        with transaction() as db:
            stopped_days = list(db.scalars(select(WechatShippingRun.business_date).where(
                WechatShippingRun.appid == appid, WechatShippingRun.status == "running",
            )))
            app = db.get(WechatMiniProgram, appid, with_for_update=True)
        for stopped_day in stopped_days:
            self._recover(transaction, app, stopped_day)

        with transaction() as db:
            now = self.now()
            app = db.get(WechatMiniProgram, appid, with_for_update=True)
            existing = db.get(WechatShippingRun, (appid, day), with_for_update=True) if day else None
            queued = existing is not None and existing.retry_at is not None
            previous = (existing.executions or []) if existing else []
            if queued:
                if existing.retry_at > now:
                    return
                plan = previous[-1]
                if (not app.is_orders_enabled or app.shipping_time is None
                        or app.schedule_updated_at.isoformat() != plan["schedule_version"]
                        or (plan["scope"] == "pending" and day != local_day(now))):
                    existing.retry_at = None
                    existing.executions = [*existing.executions[:-1], {**plan, "cancelled": "expired_or_changed"}]
                    if db.get(SystemSetting, WEBHOOK_KEY):
                        existing.notify_at = now
                    return
                previous = previous[:-1]
            else:
                if day is None or due_at(now, app) != day:
                    return
                if existing and (existing.status != "interrupted" or existing.error_code != "WECHAT_WORKER_INTERRUPTED"):
                    return
                plan = {"kind": "resume" if existing else "scheduled", "scope": "pending"}
            run_id = (appid, day)
            scope = plan["scope"]
            entry = {**plan, "started_at": now.isoformat()}
            if existing:
                existing.executions = [*previous, entry]
                existing.retry_at = None
                existing.notify_at = None
                existing.status = "running"
                existing.finished_at = None
                existing.error_code = None
                description = existing.inputs["item_description"]
                number = len(existing.executions)
            else:
                description, number = app.item_description, 1
                db.add(WechatShippingRun(
                    appid=appid, business_date=day, started_at=now, status="running", executions=[entry],
                    inputs={"shipping_time": app.shipping_time.strftime("%H:%M") if app.shipping_time else None,
                            "item_description": app.item_description,
                            "delivery_mode": 1, "logistics_type": 2, "order_state": 1},
                    processed=0, succeeded=0, failed=0, unconfirmed=0,
                ))

        request_id = f"shipping:{appid}:{day}:{number}"
        log.info("wechat.shipping_started request_id=%s trigger=%s", request_id, entry["kind"])
        try:
            client = client_for(app, self.settings, request_id)
            orders = {order.transaction_id: order for order in client.pending_orders()}
        except WechatError as exc:
            # 完整拉取所有分页之前没有发送发货请求，只有此阶段可以自动重试。
            self._finish(transaction, run_id, exc.code, error_reason("获取待发货订单", exc),
                         retry_app=app if scope == "pending" else None)
            return

        with transaction() as db:
            tracked = dict(db.execute(select(WechatShippingAttempt.transaction_id, WechatShippingAttempt.status)
                                      .where(WechatShippingAttempt.appid == appid,
                                             WechatShippingAttempt.business_date == day)).all())
        targets = tracked if scope == "recorded" else orders
        reasons = []
        for tid in targets:
            prior = tracked.get(tid)
            if prior == "succeeded" or (prior == "failed" and scope != "recorded"):
                continue
            if stop is not None and stop.is_set():
                self._finish(transaction, run_id, "WECHAT_WORKER_INTERRUPTED", "发货服务中断")
                return
            order = orders.get(tid)
            try:
                state, confirmed = client.order_status(tid)
            except WechatError as exc:
                reasons.append(error_reason("订单状态核验", exc))
                if prior is None:
                    self._record(transaction, run_id, tid, "failed")
                continue
            if confirmed:
                if prior:
                    self._record(transaction, run_id, tid, "succeeded")
                continue
            if prior == "unconfirmed":
                reasons.append("上次上报结果待核实，未重复提交")
                continue
            if not order or state != 1:
                if prior:
                    reasons.append("订单不在待发货列表或状态已变化，未重新上报")
                continue
            with transaction() as db:
                current = db.get(WechatMiniProgram, appid, with_for_update=True)
                changed = not current.is_orders_enabled or (
                    current.shipping_time, current.item_description, current.schedule_updated_at
                ) != (app.shipping_time, app.item_description, app.schedule_updated_at)
                # 其他日期也可能已为同一支付单提交过，尤其是历史任务人工补发。
                blocked = db.scalar(select(WechatShippingAttempt.status).where(
                    WechatShippingAttempt.appid == appid, WechatShippingAttempt.transaction_id == tid,
                    WechatShippingAttempt.business_date != day,
                    WechatShippingAttempt.status.in_(("unconfirmed", "succeeded")),
                ).limit(1))
                if not changed and not blocked:
                    self._set_order_status(db, run_id, tid, "unconfirmed")
            if changed:
                self._finish(transaction, run_id, "WECHAT_SCHEDULE_CHANGED", "发货计划已变更")
                return
            if blocked:
                if prior:
                    reasons.append("其他任务已提交该订单，未重复上报")
                continue
            result, failure = client.report_shipping(order, description)
            if failure:
                reasons.append(error_reason("发货上报", failure))
            if result != "unconfirmed":
                self._record(transaction, run_id, tid, result)
        self._finish(transaction, run_id, reason="；".join(dict.fromkeys(reasons))[:500] or None)

    def _recover(self, transaction, app, day):
        run_id = (app.appid, day)
        with transaction() as db:
            ids = list(db.scalars(select(WechatShippingAttempt.transaction_id).where(
                WechatShippingAttempt.appid == app.appid, WechatShippingAttempt.business_date == day,
                WechatShippingAttempt.status == "unconfirmed",
            )))
        if ids:
            try:
                client = client_for(app, self.settings, f"shipping:{app.appid}:{day}:recovery")
            except WechatError:
                pass
            else:
                for transaction_id in ids:
                    if client.shipping_confirmed(transaction_id):
                        self._record(transaction, run_id, transaction_id, "succeeded")
        self._finish(transaction, run_id, "WECHAT_WORKER_INTERRUPTED", "发货服务中断")

    def _record(self, transaction, run_id, transaction_id, status):
        with transaction() as db:
            self._set_order_status(db, run_id, transaction_id, status)

    @staticmethod
    def _set_order_status(db, run_id, transaction_id, status):
        # 已有订单只调整分类计数，处理总数始终等于不同支付单的数量。
        run = db.get(WechatShippingRun, run_id, with_for_update=True)
        attempt = db.get(WechatShippingAttempt, (*run_id, transaction_id))
        if attempt is None:
            run.processed += 1
            db.add(WechatShippingAttempt(appid=run.appid, business_date=run.business_date,
                                         transaction_id=transaction_id, status=status))
        else:
            if attempt.status == "succeeded" or attempt.status == status:
                return
            if attempt.status == "failed":
                run.failed -= 1
            else:
                run.unconfirmed -= 1
            attempt.status = status
        if status == "succeeded":
            run.succeeded += 1
        elif status == "failed":
            run.failed += 1
        else:
            run.unconfirmed += 1

    def _finish(self, transaction, run_id, error=None, reason=None, *, retry_app=None):
        with transaction() as db:
            run = db.get(WechatShippingRun, run_id, with_for_update=True)
            entries = run.executions or [{"kind": "legacy", "started_at": run.started_at.isoformat()}]
            if error == "WECHAT_WORKER_INTERRUPTED" and entries[-1].get("scope") == "recorded":
                # 人工补发不可恢复为扫描全部待发货订单的日常任务。
                run.status = "partial" if run.unconfirmed or run.succeeded else "failed"
            elif error in {"WECHAT_WORKER_INTERRUPTED", "WECHAT_SCHEDULE_CHANGED"}:
                run.status = "interrupted"
            elif run.unconfirmed or (run.failed and run.succeeded):
                run.status = "partial"
            elif error or run.failed:
                run.status = "failed"
            else:
                run.status = "succeeded"
            run.finished_at = self.now()
            run.error_code = error
            run.executions = [*entries[:-1], {**entries[-1], **snapshot(run),
                              "finished_at": run.finished_at.isoformat(), "reason": reason}]
            next_try = run.finished_at + RETRY_DELAY
            if (retry_app and not run.processed and retry_count(run) < MAX_RETRIES
                    and local_day(next_try) == run.business_date):
                queue_retry(run, retry_app, next_try, "auto", "pending")
            elif run.status != "interrupted" and db.get(SystemSetting, WEBHOOK_KEY):
                run.notify_at = run.finished_at
        log.info("wechat.shipping_finished request_id=shipping:%s:%s:%d status=%s processed=%s "
                 "succeeded=%s failed=%s unconfirmed=%s error=%s retry_at=%s",
                 run.appid, run.business_date, len(entries), run.status, run.processed,
                 run.succeeded, run.failed, run.unconfirmed, error, run.retry_at)


def main():
    logging.basicConfig(level=logging.INFO)
    runtime = get_runtime()
    if runtime is None:
        raise SystemExit("微信发货 worker 需要已配置数据库和会话密钥")
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    worker = ShippingWorker(runtime.sessions, get_settings())
    while not stop.is_set():
        try:
            worker.run_once(stop)
        except Exception as exc:
            log.error("wechat.shipping_poll_error error_type=%s", type(exc).__name__)
        stop.wait(20)


if __name__ == "__main__":
    main()
