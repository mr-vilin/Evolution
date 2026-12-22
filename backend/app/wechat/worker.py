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
        day = now.replace(tzinfo=timezone.utc).astimezone(BEIJING).date()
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
            )
            interrupted = exists().where(
                WechatShippingRun.appid == WechatMiniProgram.appid, WechatShippingRun.status == "running",
            )
            apps = list(db.scalars(select(WechatMiniProgram).where(
                (WechatMiniProgram.shipping_time.is_not(None) & (~recorded_today | resumable_today)) | interrupted
            ).order_by(WechatMiniProgram.shipping_time, WechatMiniProgram.appid)))
            candidates = [(app.appid, due_at(now, app)) for app in apps]
        for appid, business_date in candidates:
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
            existing = db.get(WechatShippingRun, (appid, day)) if day else None
            if day is None or due_at(now, app) != day or (existing and existing.status not in {"interrupted", "running"}):
                return
            run_id = (appid, day)
            if existing:
                existing.status = "running"
                existing.finished_at = None
                existing.error_code = None
            else:
                db.add(WechatShippingRun(
                    appid=appid, business_date=day, started_at=now, status="running",
                    inputs={"shipping_time": app.shipping_time.strftime("%H:%M") if app.shipping_time else None,
                            "item_description": app.item_description,
                            "delivery_mode": 1, "logistics_type": 2, "order_state": 1},
                    processed=0, succeeded=0, failed=0, unconfirmed=0,
                ))

        request_id = f"shipping:{appid}:{day}"
        log.info("wechat.shipping_started request_id=%s appid=%s", request_id, appid)
        try:
            client = client_for(app, self.settings, request_id)
            orders = client.pending_orders()
            for order in orders:
                if stop is not None and stop.is_set():
                    self._finish(transaction, run_id, "WECHAT_WORKER_INTERRUPTED")
                    return
                with transaction() as db:
                    attempt = db.get(WechatShippingAttempt, (*run_id, order.transaction_id))
                    if attempt and attempt.status in {"succeeded", "failed"}:
                        continue
                    had_unconfirmed = bool(attempt and attempt.status == "unconfirmed")
                try:
                    state, already_shipped = client.order_status(order.transaction_id)
                except WechatError:
                    # 未能确认仍待发货。记录该单失败，避免提交可能重复的发货请求。
                    precheck_failed = True
                else:
                    if state != 1 or already_shipped:
                        if had_unconfirmed and already_shipped:
                            self._resolve(transaction, run_id, order.transaction_id, "succeeded")
                        continue
                    precheck_failed = False
                with transaction() as db:
                    current = db.get(WechatMiniProgram, appid, with_for_update=True)
                    changed = not current.is_orders_enabled or (
                        current.shipping_time, current.item_description, current.schedule_updated_at
                    ) != (app.shipping_time, app.item_description, app.schedule_updated_at)
                    if not changed:
                        run = db.get(WechatShippingRun, run_id)
                        run.processed += 1
                        if precheck_failed:
                            run.failed += 1
                        else:
                            run.unconfirmed += 1
                        if not had_unconfirmed:
                            db.add(WechatShippingAttempt(
                                appid=appid, business_date=day, transaction_id=order.transaction_id,
                                status="failed" if precheck_failed else "unconfirmed",
                            ))
                if changed:
                    self._finish(transaction, run_id, "WECHAT_SCHEDULE_CHANGED")
                    return
                if precheck_failed:
                    continue
                result = client.report_shipping(order, app.item_description)
                if result != "unconfirmed":
                    self._resolve(transaction, run_id, order.transaction_id, result)
        except WechatError as exc:
            self._finish(transaction, run_id, exc.code)
        else:
            self._finish(transaction, run_id)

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
                        self._resolve(transaction, run_id, transaction_id, "succeeded")
        self._finish(transaction, run_id, "WECHAT_WORKER_INTERRUPTED")

    def _resolve(self, transaction, run_id, transaction_id, result):
        with transaction() as db:
            attempt = db.get(WechatShippingAttempt, (*run_id, transaction_id))
            if attempt.status != "unconfirmed":
                return
            attempt.status = result
            run = db.get(WechatShippingRun, run_id)
            run.unconfirmed -= 1
            if result == "succeeded":
                run.succeeded += 1
            else:
                run.failed += 1

    def _finish(self, transaction, run_id, error=None):
        with transaction() as db:
            run = db.get(WechatShippingRun, run_id)
            if error in {"WECHAT_WORKER_INTERRUPTED", "WECHAT_SCHEDULE_CHANGED"}:
                run.status = "interrupted"
            elif run.unconfirmed or (run.failed and run.succeeded):
                run.status = "partial"
            elif error or run.failed:
                run.status = "failed"
            else:
                run.status = "succeeded"
            run.finished_at = self.now()
            run.error_code = error
            if run.status != "interrupted" and db.get(SystemSetting, WEBHOOK_KEY):
                run.notify_at = run.finished_at
        log.info("wechat.shipping_finished request_id=shipping:%s:%s appid=%s date=%s status=%s processed=%s succeeded=%s failed=%s unconfirmed=%s",
                 run.appid, run.business_date, run.appid, run.business_date, run.status,
                 run.processed, run.succeeded, run.failed, run.unconfirmed)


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
