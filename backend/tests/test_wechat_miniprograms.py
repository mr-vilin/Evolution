from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from app.config import Settings, get_settings
from app.dependencies import get_admin_identity, get_runtime
from app.main import app
from app.persistence.models import ChangeLog, SystemSetting, WechatMiniProgram
from app.wechat import client as upstream
from app.wechat.worker import BEIJING, ShippingWorker
from app.wechat.notifications import INTERVAL, WEBHOOK_KEY, send_message

BASE = "/admin/api/wechat/miniprograms"
APPID = "wxbdb25e171b178bb0"
URL_APPID = "wx1234567890abcdef"
WRITE = {"X-CSRF-Token": "fixture-csrf"}


class WechatResponses:
    def __init__(self):
        self.uploaded = []
        self.lookups = {}
        self.reject_token = False
        self.terminate_during_upload = False

    def __call__(self, request):
        path = request.url.path
        params = request.url.params
        body = json.loads(request.content) if request.content else {}
        if path == "/cgi-bin/stable_token":
            assert body == dict(grant_type="client_credential", appid=APPID, secret="test-secret", force_refresh=False)
            return httpx.Response(200, json={"access_token": "stable-token", "expires_in": 7200})
        if path == "/provider":
            assert request.method == "GET"
            assert request.headers["Authorization"] == "Bearer test-bearer"
            assert request.headers["Host"] == "example.com"
            assert request.extensions["sni_hostname"] == "example.com"
            return httpx.Response(200, json={
                "success": True, "code": 200, "result": {"appid": URL_APPID, "accessToken": "hosted-token"},
            })
        if path == "/wxa/charge/usage/get":
            assert request.method == "GET"
            assert params["access_token"] in ("stable-token", "hosted-token")
            return httpx.Response(200, json=self.usage(params))
        if path.endswith("/get_order_list"):
            assert body["order_state"] == 1
            ids = ("accepted", "closed") if "last_index" not in body else ("closed", "failed", "unknown")
            return httpx.Response(200, json={
                "errcode": 0, "has_more": "last_index" not in body, "last_index": "next",
                "order_list": [{"transaction_id": order_id, "openid": "test-payer", "order_state": 1} for order_id in ids],
            })
        if path.endswith("/get_order"):
            order_id = body["transaction_id"]
            self.lookups[order_id] = self.lookups.get(order_id, 0) + 1
            shipped = order_id == "closed" or (order_id == "accepted" and self.lookups[order_id] == 2)
            return httpx.Response(200, json={
                "errcode": 0, "order": {"transaction_id": order_id, "order_state": 2 if shipped else 1},
            })
        assert path.endswith("/upload_shipping_info")
        order = body["order_key"]
        assert order["order_number_type"] == 2
        assert body["payer"] == {"openid": "test-payer"}
        assert body["delivery_mode"] == 1 and body["logistics_type"] == 2
        assert body["shipping_list"] == [{"item_desc": "煲珠公物料"}]
        assert datetime.fromisoformat(body["upload_time"]).tzinfo is not None
        self.uploaded.append(order["transaction_id"])
        if self.terminate_during_upload:
            raise KeyboardInterrupt()
        if order["transaction_id"] in ("accepted", "unknown"):
            raise httpx.ReadTimeout("simulated")
        return httpx.Response(200, json={"errcode": 10060014})

    def usage(self, params):
        if self.reject_token:
            return {"errcode": 40001}
        if params["spuId"] == "10000086":
            return {"errcode": 0, "total": 0}
        assert params["spuId"] == "10000077" and params["limit"] == "20"
        records = [
            {"pkgId": "first", "status": 1, "all": "10", "used": "3"},
            {"pkgId": "expired", "status": 3, "all": "100", "used": "0"},
            {"pkgId": "second", "status": 1, "all": "4", "used": "1"},
        ]
        return {"errcode": 0, "total": 3, "detailList": records[:2] if params["offset"] == "0" else records[2:]}


def test_usage_accepts_wechat_aggregate_shape_for_realtime_component(monkeypatch):
    client = upstream.WechatClient("wxbdb25e171b178bb0", "secret", {"app_secret": "test-secret"}, "request")
    monkeypatch.setattr(client, "_call", lambda *_args, **_kwargs: {
        "errcode": 0, "effectiveAll": "100", "effectiveUse": "37", "total": 0,
    })
    assert client.remaining("real_time") == 63


@pytest.fixture
def scenario(sqlite_sessions, monkeypatch):
    sessions = sqlite_sessions
    settings = Settings(session_secret="test-session", wechat_credential_encryption_key=Fernet.generate_key().decode())
    csrf_hash = hmac.new(b"test-session", b"fixture-csrf", hashlib.sha256).hexdigest()
    admin = SimpleNamespace(open_id="test-admin", csrf_hash=csrf_hash)
    monkeypatch.setitem(app.dependency_overrides, get_runtime, lambda: SimpleNamespace(sessions=sessions))
    monkeypatch.setitem(app.dependency_overrides, get_admin_identity, lambda: admin)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    wx = WechatResponses()
    monkeypatch.setattr(upstream, "_send", wx)
    monkeypatch.setattr(upstream.socket, "getaddrinfo", lambda *_args, **_kwargs: [(2, 1, 6, "", ("8.8.8.8", 443))])
    with TestClient(app) as api:
        yield api, wx, sessions, settings


def test_both_registration_modes_read_remaining_usage_without_exposing_credentials(scenario):
    api, wx, _, _ = scenario
    form = {"appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"}}
    assert api.get(BASE).json()["data"] == []
    assert api.post(BASE, json=form).status_code == 403
    result = api.post(BASE, json=form, headers=WRITE)
    assert result.status_code == 201
    assert "test-secret" not in result.text and "X-Request-ID" in result.headers
    assert api.post(BASE, json=form, headers=WRITE).status_code == 409
    url = api.post(BASE, headers=WRITE, json={
        "appid": URL_APPID, "name": "另一家店",
        "credential": {"mode": "url", "url": "https://example.com/provider", "bearer_token": "test-bearer"},
        "orders": {"shipping": None},
    })
    assert url.status_code == 201
    assert "test-bearer" not in url.text and "example.com" not in url.text
    assert {row["appid"] for row in api.get(BASE).json()["data"]} == {APPID, URL_APPID}
    data = api.get(f"{BASE}/{URL_APPID}/overview").json()["data"]
    assert data["connected"]
    assert [data[key]["value"] for key in ("quick", "real_time", "pending")] == ["10", "0", 4]
    wx.reject_token = True
    bad = api.get(f"{BASE}/{APPID}/overview").json()["data"]
    assert not bad["connected"] and bad["quick"]["value"] is None and bad["pending"] is None


def test_settings_mask_credentials_and_validate_replacements_before_saving(scenario, monkeypatch):
    api, _, sessions, _ = scenario
    path = f"{BASE}/{APPID}/settings"
    calls = []

    def access_token(client):
        calls.append((client.mode, client.credentials))
        if client.credentials.get("app_secret") == "rejected-secret":
            raise upstream.WechatError("WECHAT_TOKEN_UNAVAILABLE", "无法获取令牌")
        return "fixture-token"

    monkeypatch.setattr(upstream.WechatClient, "access_token", access_token)
    original_url = "https://example.com/private-provider?key=query-secret"
    original_bearer = "1111hidden2222"
    initial = api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "orders": {"shipping": None},
        "credential": {"mode": "url", "url": original_url, "bearer_token": original_bearer},
    })
    assert initial.status_code == 201
    preview = api.get(path)
    assert preview.headers["Cache-Control"] == "no-store"
    assert preview.json()["data"]["credential"] == {
        "mode": "url", "masked_url": "https://example.com/****ider", "masked_bearer_token": "1111****2222",
    }
    assert "query-secret" not in preview.text
    assert api.patch(path, json={"name": "无权限"}).status_code == 403
    assert api.patch(path, headers=WRITE, json={"name": "已改名"}).json()["data"] == {
        "appid": APPID, "name": "已改名", "orders": {"shipping": None},
    }
    assert len(calls) == 1

    updated_url = "https://example.com/different-path"
    assert api.patch(path, headers=WRITE, json={"credential": {"mode": "url", "url": updated_url}}).status_code == 200
    assert calls[-1] == ("url", {"url": updated_url, "bearer_token": original_bearer})
    new_origin = "https://other.example.com/different-path"
    blocked = api.patch(path, headers=WRITE, json={"credential": {"mode": "url", "url": new_origin}})
    assert blocked.status_code == 422
    assert len(calls) == 2
    assert api.patch(path, headers=WRITE, json={"credential": {
        "mode": "url", "url": new_origin, "bearer_token": None,
    }}).status_code == 200
    assert calls[-1] == ("url", {"url": new_origin})
    assert api.get(path).json()["data"]["credential"]["masked_bearer_token"] is None

    failed = api.patch(path, headers=WRITE, json={
        "name": "不会保存", "orders": None,
        "credential": {"mode": "secret", "app_secret": "rejected-secret"},
    })
    assert failed.status_code == 502 and "rejected-secret" not in failed.text
    assert api.get(path).json()["data"]["name"] == "已改名"
    assert api.patch(path, headers=WRITE, json={
        "orders": None, "credential": {"mode": "secret", "app_secret": "replacement-secret"},
    }).status_code == 200
    settings = api.get(path).json()["data"]
    assert settings["orders"] is None
    assert settings["credential"] == {"mode": "secret", "masked_url": None, "masked_bearer_token": None}
    with sessions() as db:
        changes = list(db.scalars(select(ChangeLog).where(ChangeLog.object_type == "wechat_miniprogram")))
        audit = json.dumps([(entry.before_data, entry.after_data) for entry in changes])
    assert len(changes) == 5
    assert not any(secret in audit for secret in (original_bearer, original_url, new_origin, "replacement-secret"))


def test_daily_shipping_rechecks_orders_and_records_confirmed_and_uncertain_results(scenario):
    api, wx, sessions, settings = scenario
    app = api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
        "orders": {"shipping": {"time": "09:00", "item_description": "煲珠公物料"}},
    })
    assert app.status_code == 201
    local = (datetime.now(BEIJING) + timedelta(days=1)).replace(hour=8, minute=59, second=0, microsecond=0)
    early = local.astimezone(timezone.utc).replace(tzinfo=None)
    ShippingWorker(sessions, settings, now=lambda: early).run_once()
    assert wx.uploaded == []
    worker = ShippingWorker(sessions, settings, now=lambda: early + timedelta(minutes=2))
    worker.run_once()
    worker.run_once()
    records = api.get(f"{BASE}/{APPID}/shipping-runs?order_by=finished_at&sort=asc").json()["data"]
    assert len(records) == 1 and records[0]["status"] == "partial"
    assert [records[0][key] for key in ("processed", "succeeded", "failed", "unconfirmed")] == [3, 1, 1, 1]
    assert wx.uploaded == ["accepted", "failed", "unknown"]
    assert "test-payer" not in json.dumps(records)
    assert api.put(f"{BASE}/{APPID}/orders", headers=WRITE, json={"orders": {"shipping": None}}).status_code == 200
    ShippingWorker(sessions, settings, now=lambda: early + timedelta(days=1, minutes=2)).run_once()
    assert wx.uploaded == ["accepted", "failed", "unknown"]


def _shipping_fixture(scenario, monkeypatch):
    api, wx, sessions, settings = scenario
    assert api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
        "orders": {"shipping": {"time": "09:00", "item_description": "煲珠公物料"}},
    }).status_code == 201
    local = (datetime.now(BEIJING) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    clock = [local.astimezone(timezone.utc).replace(tzinfo=None)]
    monkeypatch.setattr("app.wechat.router.utcnow", lambda: clock[0])
    path = f"{BASE}/{APPID}/shipping-runs"

    def tick(minutes=0):
        clock[0] += timedelta(minutes=minutes)
        ShippingWorker(sessions, settings, now=lambda: clock[0]).run_once()
        return api.get(path).json()["data"][0]

    return tick, path + "/" + str(local.date()) + "/retry", clock


def test_shipping_retries_list_only_three_times_across_worker_restarts(scenario, monkeypatch):
    tick, _, _ = _shipping_fixture(scenario, monkeypatch)
    calls = []
    def reject(request):
        if request.url.path.endswith("get_order_list"):
            calls.append(1)
            return httpx.Response(200, json={"errcode": 40001})
        return scenario[1](request)
    monkeypatch.setattr(upstream, "_send", reject)
    row = tick()
    assert "40001" in row["failure_reason"] and "令牌" in row["failure_reason"]
    assert row["retry_at"] and row["retry_count"] == 0
    for count in range(1, 4):
        assert tick(14)["retry_count"] == count - 1
        row = tick(1)
        assert row["retry_count"] == count
    assert row["status"] == "failed" and not row["retry_at"]
    assert tick(60)["retry_count"] == 3
    assert len(calls) == 8  # 每轮含一次即时刷新令牌


@pytest.mark.parametrize("manual", [False, True])
def test_shipping_list_recovers_and_notifies_only_on_completion(scenario, monkeypatch, manual):
    api, wx, _, _ = scenario
    tick, retry, _ = _shipping_fixture(scenario, monkeypatch)
    assert api.put(BASE + "/notification-webhook", headers=WRITE,
                   json={"url": "https://example.com/hook"}).status_code == 200
    sent, calls = [], []

    def pending(self):
        calls.append(1)
        if len(calls) == 1:
            raise upstream.WechatError("WECHAT_NETWORK_ERROR", "网络异常")
        return [upstream.PendingOrder("accepted", "test-payer")]

    monkeypatch.setattr(upstream.WechatClient, "pending_orders", pending)
    monkeypatch.setattr("app.wechat.notifications.send_message", lambda *args: sent.append(args[-1]) or True)
    row = tick()
    assert row["retry_scope"] == "pending" and row["retry_at"] and not sent
    if manual:
        body = {"revision": row["revision"]}
        assert api.post(retry, json=body).status_code == 403
        assert api.post(retry, headers=WRITE, json=body).status_code == 202
        assert api.post(retry, headers=WRITE, json=body).status_code == 409
        assert len(calls) == 1
    row = tick(1 if manual else 15)
    assert row["status"] == "succeeded" and row["succeeded"] == 1
    assert row["retry_at"] is None and row["failure_reason"] is None
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 409
    tick(20)
    assert len(sent) == 1 and len(calls) == 2 and wx.uploaded == ["accepted"]


def test_manual_retry_only_rechecks_recorded_orders_and_preserves_unique_counts(scenario, monkeypatch):
    api, wx, _, _ = scenario
    tick, retry, clock = _shipping_fixture(scenario, monkeypatch)
    row = tick()
    assert row["retry_scope"] == "recorded" and not row["retry_at"]
    assert "10060014" in row["failure_reason"]
    assert (row["processed"], row["succeeded"], row["failed"], row["unconfirmed"]) == (3, 1, 1, 1)
    clock[0] += timedelta(hours=16)  # 次日凌晨，只允许本轮记录过的异常单
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 202
    monkeypatch.setattr(upstream.WechatClient, "pending_orders", lambda self: [
        upstream.PendingOrder(tid, "test-payer") for tid in ("accepted", "unknown", "failed", "new")])
    uploads = []
    monkeypatch.setattr(upstream.WechatClient, "report_shipping",
                        lambda self, order, description: (uploads.append(order.transaction_id) or "succeeded", None))
    row = tick()
    assert uploads == ["failed"]
    assert (row["processed"], row["succeeded"], row["failed"], row["unconfirmed"]) == (3, 2, 0, 1)
    assert "待核实" in row["failure_reason"]
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 202
    monkeypatch.setattr(upstream.WechatClient, "order_status", lambda self, tid: (2, True))
    assert tick()["status"] == "succeeded"
    assert uploads == ["failed"]


def test_interrupted_manual_retry_never_expands_scope_to_new_orders(scenario, monkeypatch):
    api, wx, _, _ = scenario
    tick, retry, _ = _shipping_fixture(scenario, monkeypatch)
    row = tick()
    submitted = list(wx.uploaded)
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 202
    def interrupt(self, tid):
        raise KeyboardInterrupt()
    with monkeypatch.context() as patch:
        patch.setattr(upstream.WechatClient, "order_status", interrupt)
        with pytest.raises(KeyboardInterrupt):
            tick()
    monkeypatch.setattr(upstream.WechatClient, "pending_orders",
                        lambda self: [upstream.PendingOrder("new", "test-payer")])
    assert tick(1)["status"] == "partial"
    assert tick(1)["retry_scope"] == "recorded"
    assert wx.uploaded == submitted


def test_precheck_failure_and_disabled_shipping_stop_manual_retry(scenario, monkeypatch):
    api, wx, _, _ = scenario
    tick, retry, _ = _shipping_fixture(scenario, monkeypatch)
    def fail(self, tid):
        raise upstream.WechatError("WECHAT_API_REJECTED", "微信拒绝请求", upstream_code=40001)
    monkeypatch.setattr(upstream.WechatClient, "order_status", fail)
    row = tick()
    assert "订单状态核验" in row["failure_reason"] and "40001" in row["failure_reason"]
    assert row["failed"] == 4 and not row["retry_at"]
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 202
    assert api.put(f"{BASE}/{APPID}/orders", headers=WRITE, json={"orders": {"shipping": None}}).status_code == 200
    monkeypatch.setattr(upstream.WechatClient, "order_status", lambda self, tid: (1, False))
    row = tick(1)
    assert not row["retry_at"] and not row["retry_scope"] and not wx.uploaded
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 409


def test_old_list_failure_is_not_replayed_across_beijing_midnight(scenario, monkeypatch):
    api, wx, _, _ = scenario
    tick, retry, clock = _shipping_fixture(scenario, monkeypatch)
    def fail(self):
        raise upstream.WechatError("WECHAT_NETWORK_ERROR", "网络异常")
    monkeypatch.setattr(upstream.WechatClient, "pending_orders", fail)
    clock[0] = clock[0].replace(hour=15, minute=50)
    row = tick()
    assert not row["retry_at"]
    assert not tick(15)["retry_scope"]
    assert api.post(retry, headers=WRITE, json={"revision": row["revision"]}).status_code == 409
    assert not wx.uploaded


def test_worker_recovery_rechecks_the_interrupted_submission_without_sending_it_again(scenario):
    api, wx, sessions, settings = scenario
    response = api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
        "orders": {"shipping": {"time": "09:00", "item_description": "煲珠公物料"}},
    })
    assert response.status_code == 201
    local = (datetime.now(BEIJING) + timedelta(days=1)).replace(hour=9, minute=1)
    now = local.astimezone(timezone.utc).replace(tzinfo=None)
    wx.terminate_during_upload = True
    with pytest.raises(KeyboardInterrupt):
        ShippingWorker(sessions, settings, now=lambda: now).run_once()
    wx.terminate_during_upload = False
    ShippingWorker(sessions, settings, now=lambda: now + timedelta(minutes=1)).run_once()
    records = api.get(f"{BASE}/{APPID}/shipping-runs").json()["data"]
    assert len(records) == 1 and records[0]["status"] == "partial"
    assert records[0]["succeeded"] >= 1 and records[0]["unconfirmed"] >= 0
    assert wx.uploaded.count("accepted") == 1


def test_daily_quota_notifications_retry_and_deduplicate_by_beijing_date(scenario, monkeypatch):
    api, wx, sessions, settings = scenario
    now = datetime(2026, 12, 22, 1, 30)  # 北京时间 09:30
    monkeypatch.setattr("app.wechat.router.utcnow", lambda: now)
    path = BASE + "/notification-webhook"
    url = "https://open.feishu.cn/hook/test-secret-url"
    form = {"appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
            "notifications": {"quick": 10, "real_time": 1}}
    assert api.post(BASE, headers=WRITE, json=form).status_code == 201
    assert api.post(BASE, headers=WRITE, json={
        "appid": URL_APPID, "name": "未开启通知的小程序",
        "credential": {"mode": "url", "url": "https://example.com/provider", "bearer_token": "test-bearer"},
    }).status_code == 201
    values = {"quick": 10, "real_time": 0}
    reads, messages = [], []
    reject = True

    def read(client, component):
        reads.append((client.appid, component))
        if values[component] is None:
            raise upstream.invalid_response()
        return values[component]

    def send(request):
        if request.url.path != "/hook/test-secret-url":
            return wx(request)
        assert request.url.host == "8.8.8.8"
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "open.feishu.cn"
        messages.append((request.headers["Idempotency-Key"], json.loads(request.content)["content"]["text"]))
        return httpx.Response(200, json={"code": 1 if reject else 0})

    monkeypatch.setattr(upstream.WechatClient, "remaining", read)
    monkeypatch.setattr(upstream, "_send", send)
    def tick(steps=1):
        nonlocal now
        now += INTERVAL * steps
        ShippingWorker(sessions, settings, now=lambda: now).run_once()

    tick()
    assert not reads
    assert api.put(path, json={"url": url}).status_code == 403
    assert api.put(path, headers=WRITE, json={"url": "http://localhost/test-secret-url"}).status_code == 422
    unsigned = {"configured": True, "signature_enabled": False}
    assert api.put(path, headers=WRITE, json={"url": url}).json()["data"] == unsigned
    assert api.get(path).json()["data"] == unsigned
    with sessions() as db:
        assert "test-secret-url" not in db.get(SystemSetting, WEBHOOK_KEY).value
        assert all("test-secret-url" not in str(c.after_data) for c in db.scalars(select(ChangeLog)))
    tick(0)
    assert not reads  # 09:45，配置 Webhook 不会立即发送
    tick()
    tick(0)
    assert len(reads) == 2 and len(messages) == 1 and "剩余 0 次" in messages[0][1]
    reject = False
    tick()
    assert messages[0] == messages[1]
    assert api.put(path, headers=WRITE, json={"url": url}).status_code == 200
    tick()
    assert len(messages) == 2 and {appid for appid, _ in reads} == {APPID}
    assert reads == [(APPID, "quick"), (APPID, "real_time"), (APPID, "real_time")]
    now = datetime(2026, 12, 23, 1, 59)
    tick(0)
    assert len(messages) == 2
    values["quick"] = None
    now += timedelta(minutes=1)
    tick(0)
    assert len(messages) == 3 and messages[0][0] != messages[-1][0]
    assert "实时验证" in messages[-1][1]
    values.update(quick=9, real_time=1)
    tick()
    assert len(messages) == 4 and "快速验证" in messages[-1][1]
    rules = f"{BASE}/{APPID}/settings"
    assert api.patch(rules, headers=WRITE, json={"notifications": {"quick": -1}}).status_code == 422
    assert api.patch(rules, headers=WRITE, json={"notifications": {"time": "24:00"}}).status_code == 422
    assert api.patch(rules, headers=WRITE, json={"notifications": {"quick": None}}).status_code == 200
    assert api.get(rules).json()["data"]["notifications"] == {"quick": None, "real_time": 1, "time": "10:00"}
    assert api.patch(rules, headers=WRITE, json={"notifications": {"time": "00:05"}}).status_code == 200
    assert api.patch(rules, headers=WRITE, json={"notifications": {"real_time": 2}}).status_code == 200
    assert api.get(rules).json()["data"]["notifications"]["time"] == "00:05"
    reads.clear()
    now = datetime(2026, 12, 23, 16, 4)
    tick(0)
    assert not reads
    now += timedelta(minutes=1)
    tick(0)
    assert reads == [(APPID, "real_time")]
    assert len(messages) == 5 and messages[-1][0].endswith("2026-12-24")
    assert api.put(path, headers=WRITE, json={"url": None}).json()["data"] == {"configured": False, "signature_enabled": False}
    now += timedelta(days=1)
    tick(0)
    assert len(reads) == 1


def test_legacy_quota_schedule_and_same_day_time_change(scenario, monkeypatch):
    api, _, sessions, settings = scenario
    now = datetime(2026, 12, 22, 1, 45)
    monkeypatch.setattr("app.wechat.router.utcnow", lambda: now)
    assert api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
        "notifications": {"quick": 20},
    }).status_code == 201
    assert api.put(BASE + "/notification-webhook", headers=WRITE,
                   json={"url": "https://example.com/notify"}).status_code == 200
    with sessions.begin() as db:
        program = db.get(WechatMiniProgram, APPID)
        program.quota_alerts = {"quick": {"id": "old", "remaining": "10", "sent": True}}
        program.quota_check_at = now
    sent = []
    def notify(ciphertext, settings, message, event_id):
        sent.append(event_id)
        return True

    monkeypatch.setattr("app.wechat.notifications.send_message", notify)
    worker = ShippingWorker(sessions, settings, now=lambda: now)
    worker.run_once()
    assert not sent
    now += INTERVAL
    worker.run_once()
    assert len(sent) == 1
    assert api.patch(f"{BASE}/{APPID}/settings", headers=WRITE, json={"notifications": {"time": "11:00"}}).status_code == 200
    now += timedelta(hours=1)
    worker.run_once()
    assert len(sent) == 1
    now += timedelta(days=1)
    worker.run_once()
    assert len(sent) == 2 and sent[0] != sent[1]


@pytest.mark.parametrize("empty", [True, False])
def test_shipping_webhook_retries_summary_without_replaying_orders(scenario, monkeypatch, empty):
    api, wx, sessions, settings = scenario
    assert api.post(BASE, headers=WRITE, json={
        "appid": APPID, "name": "测试门店", "credential": {"mode": "secret", "app_secret": "test-secret"},
        "orders": {"shipping": {"time": "09:00", "item_description": "煲珠公物料"}},
    }).status_code == 201
    assert api.put(BASE + "/notification-webhook", headers=WRITE,
                   json={"url": "https://qyapi.weixin.qq.com/bot?key=private"}).status_code == 200
    sent = []
    def send(request):
        if request.url.path != "/bot":
            return wx(request)
        assert request.url.params["key"] == "private"
        payload = json.loads(request.content)
        assert payload["msgtype"] == "text"
        sent.append((request.headers["Idempotency-Key"], payload["text"]["content"]))
        if len(sent) == 1:
            raise httpx.ReadTimeout("simulated")
        return httpx.Response(200, json={"errcode": 0})

    if empty:
        monkeypatch.setattr(upstream.WechatClient, "pending_orders", lambda self: [])
    monkeypatch.setattr(upstream, "_send", send)
    local = (datetime.now(BEIJING) + timedelta(days=1)).replace(hour=9, minute=1)
    now = local.astimezone(timezone.utc).replace(tzinfo=None)
    for offset in (0, 1, 15, 30):
        ShippingWorker(sessions, settings, now=lambda: now + timedelta(minutes=offset)).run_once()
    assert len(sent) == 2 and sent[0] == sent[1]
    assert str(local.date()) in sent[0][1]
    expected = "处理 0 单，成功 0 单，失败 0 单，待核实 0 单" if empty else "处理 3 单，成功 1 单，失败 1 单，待核实 1 单"
    assert expected in sent[0][1]
    assert wx.uploaded == ([] if empty else ["accepted", "failed", "unknown"])


@pytest.mark.parametrize("host", ["open.feishu.cn", "oapi.dingtalk.com", "example.com"])
def test_signed_webhook_credentials_and_request(scenario, monkeypatch, host, caplog):
    api, _, sessions, settings = scenario
    path = BASE + "/notification-webhook"
    url = f"https://{host}/hook?access_token=demo-robot"
    assert api.put(path, headers=WRITE, json={"url": url}).status_code == 200
    invalid = api.put(path, headers=WRITE, json={"signing_secret": "demo-secret "})
    assert invalid.status_code == 422 and "demo-secret" not in invalid.text
    signed = {"configured": True, "signature_enabled": True}
    assert api.put(path, headers=WRITE, json={"signing_secret": "demo-secret"}).json()["data"] == signed
    assert api.get(path).json()["data"] == signed
    assert api.put(path, headers=WRITE, json={"url": "https://example.org/new"}).status_code == 422
    assert api.put(path, headers=WRITE, json={
        "url": "https://qyapi.weixin.qq.com/hook", "signing_secret": "demo-secret",
    }).status_code == 422
    with sessions() as db:
        ciphertext = db.get(SystemSetting, WEBHOOK_KEY).value
        changes = [(row.before_data, row.after_data) for row in db.scalars(select(ChangeLog))]
    monkeypatch.setattr("app.wechat.notifications.time_ns", lambda: 1599360473123000000)

    def receive(request):
        assert request.url.params["access_token"] == "demo-robot"
        assert request.headers["Host"] == host
        body = json.loads(request.content)
        if host == "oapi.dingtalk.com":
            assert request.url.params["timestamp"] == "1599360473123"
            assert request.url.params["sign"] == "xRbLIaPS6DdEctU76yBT2Wr845Q3Gnhr9KURaQuCGoM="
            assert "sign" not in body
        else:
            assert body["timestamp"] == "1599360473"
            assert body["sign"] == "3/MaVZ8JLIy4TUG+7KSFJqvUkTKd+HWY8g+56DZWq8s="
        assert "demo-secret" not in str(request.url) + str(body)
        return httpx.Response(200, json={"code": 0})

    monkeypatch.setattr(upstream, "_send", receive)
    assert send_message(ciphertext, settings, "通知", "test-event")
    assert api.put(path, headers=WRITE, json={"signing_secret": None}).json()["data"] == {
        "configured": True, "signature_enabled": False,
    }
    with sessions() as db:
        original = db.get(SystemSetting, WEBHOOK_KEY).value
        assert upstream.cipher(settings).decrypt(original.encode()).decode() == url
    for credential in ("demo-robot", "demo-secret"):
        assert credential not in ciphertext + str(changes) + caplog.text


@pytest.mark.parametrize(("host", "receipt", "expected"), [
    ("oapi.dingtalk.com", {"errcode": 0}, True),
    ("oapi.dingtalk.com", {"errcode": 310000}, False),
    ("open.larksuite.com", {}, False),
    ("example.com", {"code": 200}, True),
])
def test_webhook_receipts_and_public_destination_check(scenario, monkeypatch, host, receipt, expected):
    api, _, _, settings = scenario
    url = f"https://{host}/hook"
    ciphertext = upstream.cipher(settings).encrypt(url.encode()).decode()
    calls = []
    def post(request):
        calls.append(request)
        body = json.loads(request.content)
        if host == "oapi.dingtalk.com":
            assert body == {"msgtype": "text", "text": {"content": "测试消息"}}
        else:
            assert body == {"msg_type": "text", "content": {"text": "测试消息"}}
        return httpx.Response(200, json=receipt)
    monkeypatch.setattr(upstream, "_send", post)
    assert send_message(ciphertext, settings, "测试消息", "test-event") is expected
    monkeypatch.setattr(upstream.socket, "getaddrinfo", lambda *_a, **_kw: [(2, 1, 6, "", ("127.0.0.1", 443))])
    assert api.put(BASE + "/notification-webhook", headers=WRITE, json={"url": url}).status_code == 422
    assert not send_message(ciphertext, settings, "测试消息", "test-event")
    assert len(calls) == 1
