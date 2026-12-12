from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import Settings, get_settings
from app.dependencies import get_admin_identity, get_runtime
from app.main import app
from app.wechat import client as upstream
from app.wechat.worker import BEIJING, ShippingWorker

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
