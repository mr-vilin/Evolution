"""微信接口适配。凭据仅进入授权请求，不进入日志或返回值。"""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import logging
import re
import socket
from time import monotonic

import httpx
from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("uvicorn.error.evolution.wechat.upstream")
WECHAT = "https://api.weixin.qq.com"
INVALID_TOKEN = {40001, 40014, 42001}
UNCERTAIN_SHIPPING_ERRORS = {-1, 10060012, 10060019, 10060023}
PHONE_SPUS = {"quick": "10000077", "real_time": "10000086"}
TIMEOUTS = httpx.Timeout(8, connect=4).as_dict()


class WechatError(Exception):
    def __init__(self, code: str, message: str, *, upstream_code: int | None = None, uncertain: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.upstream_code = upstream_code
        self.uncertain = uncertain


def invalid_response():
    return WechatError("WECHAT_INVALID_RESPONSE", "微信返回的数据格式异常")


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def cipher(settings):
    key = settings.wechat_credential_encryption_key
    try:
        return Fernet(key.get_secret_value() if key else b"")
    except (TypeError, ValueError):
        raise WechatError("WECHAT_CREDENTIAL_KEY_INVALID", "微信小程序凭据加密密钥未配置或格式无效") from None


def encrypt_credentials(settings, appid, credentials):
    return cipher(settings).encrypt(json.dumps({"appid": appid, **credentials}).encode()).decode("ascii")


def decrypt_credentials(settings, app):
    fernet = cipher(settings)
    try:
        data = json.loads(fernet.decrypt(app.credential_ciphertext))
        if data.pop("appid") != app.appid:
            raise ValueError()
        return data
    except (InvalidToken, KeyError, ValueError, TypeError):
        raise WechatError("WECHAT_CREDENTIAL_UNAVAILABLE", "无法读取小程序凭据，请核对服务端加密密钥") from None


def token_url(raw: str) -> httpx.URL:
    if any(char.isspace() or not char.isprintable() for char in raw):
        raise ValueError("请输入完整的 HTTPS 地址")
    url = httpx.URL(raw)
    if url.scheme != "https" or not url.host or url.userinfo or "#" in raw:
        raise ValueError("请输入不含用户信息或片段的 HTTPS 地址")
    return url


def pinned_token_url(raw: str) -> tuple[httpx.URL, dict[str, str], dict]:
    url = token_url(raw)
    port = url.port or 443
    hostname = url.raw_host.decode("ascii")
    try:
        addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(ipaddress.ip_address(address[4][0]) for address in addresses))
    except (OSError, ValueError):
        raise WechatError("WECHAT_TOKEN_URL_DNS", "无法解析取令牌地址的域名") from None
    if not ips or any(
        not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None)
        for ip in ips
    ):
        raise WechatError("WECHAT_TOKEN_URL_NETWORK", "取令牌地址须指向公开网络")
    # 连接已验证地址，并用原始主机名验证 TLS。禁用代理及跳转，避免再次解析。
    return url.copy_with(host=str(ips[0])), {"Host": url.netloc.decode("ascii")}, {"sni_hostname": hostname}


def _send(request: httpx.Request) -> httpx.Response:
    # 直接使用同步 transport，避免通用 HTTP 客户端记录带令牌的完整 URL。
    with httpx.HTTPTransport(trust_env=False, retries=0) as transport:
        response = transport.handle_request(request)
        with closing(response):
            if not response.is_success:
                raise WechatError("WECHAT_HTTP_ERROR", "上游接口返回 HTTP 错误", uncertain=True)
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > 2_000_000:
                    raise invalid_response()
                body.extend(chunk)
            return httpx.Response(response.status_code, content=bytes(body))


@dataclass(frozen=True)
class PendingOrder:
    transaction_id: str
    openid: str | None


class WechatClient:
    def __init__(self, appid, mode, credentials, request_id):
        self.appid = appid
        self.mode = mode
        self.credentials = credentials
        self.request_id = request_id
        self.token = None
        self.token_until = 0.0

    def _request(self, action, method, url, *, params=None, body=None, headers=None, extensions=None):
        started = monotonic()
        outcome = "ok"
        try:
            request = httpx.Request(
                method, url, params=params, json=body, headers=headers,
                extensions={"timeout": TIMEOUTS, **(extensions or {})},
            )
            payload = _send(request).json()
            if not isinstance(payload, dict):
                raise invalid_response()
            code = payload.get("errcode")
            if action != "token_url" and (type(code) is not int and not (action == "stable_token" and code is None)):
                raise invalid_response()
            if action != "token_url" and code:
                message = "微信拒绝了该接口请求"
                if code in INVALID_TOKEN:
                    message = "微信接口凭据无效或已过期"
                raise WechatError(
                    "WECHAT_API_REJECTED", message, upstream_code=code,
                    uncertain=code in UNCERTAIN_SHIPPING_ERRORS,
                )
            return payload
        except WechatError as exc:
            outcome = str(exc.upstream_code) if exc.upstream_code is not None else exc.code
            raise
        except httpx.TransportError:
            outcome = "WECHAT_NETWORK_ERROR"
            raise WechatError(outcome, "上游接口网络异常或超时", uncertain=True) from None
        except (ValueError, httpx.InvalidURL, httpx.DecodingError):
            outcome = "WECHAT_INVALID_RESPONSE"
            raise invalid_response() from None
        finally:
            log.info("wechat.call request_id=%s action=%s appid=%s outcome=%s duration_ms=%d",
                     self.request_id, action, self.appid, outcome, (monotonic() - started) * 1000)

    def access_token(self):
        if self.token and self.token_until > monotonic():
            return self.token
        if self.mode == "secret":
            requested_at = monotonic()
            result = self._request("stable_token", "POST", f"{WECHAT}/cgi-bin/stable_token", body={
                "grant_type": "client_credential", "appid": self.appid,
                "secret": self.credentials["app_secret"], "force_refresh": False,
            })
            value, expires_in = result.get("access_token"), result.get("expires_in")
            if type(expires_in) is not int or expires_in <= 0:
                raise invalid_response()
            until = requested_at + max(expires_in - 60, 1)
        else:
            url, headers, extensions = pinned_token_url(self.credentials["url"])
            if self.credentials.get("bearer_token"):
                headers["Authorization"] = f"Bearer {self.credentials['bearer_token']}"
            result = self._request("token_url", "GET", url, headers=headers, extensions=extensions)
            data = result.get("result")
            if result.get("success") is not True or type(result.get("code")) is not int or result["code"] != 200 or not isinstance(data, dict):
                raise WechatError("WECHAT_TOKEN_URL_REJECTED", "取令牌地址未返回成功结果")
            if data.get("appid") != self.appid:
                raise WechatError("WECHAT_TOKEN_APPID_MISMATCH", "取令牌地址返回的 AppID 与登记值不匹配")
            value = data.get("accessToken")
            # 仅在短时间内复用同一次查询取得的值。响应时间戳不代表有效期。
            until = monotonic() + 30
        if not isinstance(value, str) or not value.strip():
            raise invalid_response()
        self.token, self.token_until = value, until
        return self.token

    def _call(self, action, path, *, method="POST", params=None, body=None):
        for attempt in range(2):
            token = self.access_token()
            try:
                return self._request(action, method, f"{WECHAT}{path}",
                                     params={"access_token": token, **(params or {})}, body=body)
            except WechatError as exc:
                if exc.upstream_code not in INVALID_TOKEN or attempt:
                    raise
                self.token = None

    def remaining(self, component):
        offset, total = 0, 0
        seen = set()
        while True:
            page = self._call("usage", "/wxa/charge/usage/get", method="GET",
                              params={"spuId": PHONE_SPUS[component], "offset": offset, "limit": 20})
            count, packages = page.get("total"), page.get("detailList")
            effective_all, effective_use = page.get("effectiveAll"), page.get("effectiveUse")
            if re.fullmatch(r"[0-9]{1,20}", str(effective_all)) and re.fullmatch(r"[0-9]{1,20}", str(effective_use)):
                return max(0, int(effective_all) - int(effective_use))
            if packages is None and count == 0:
                return total
            if type(count) is not int or count < 0 or not isinstance(packages, list):
                raise invalid_response()
            for package in packages:
                if not isinstance(package, dict) or type(package.get("status")) is not int:
                    raise invalid_response()
                if package["status"] != 1:
                    continue
                package_id = package.get("pkgId")
                if not isinstance(package_id, str) or not package_id:
                    raise invalid_response()
                if package_id not in seen:
                    capacity, usage = (str(package.get(key)) for key in ("all", "used"))
                    if not re.fullmatch(r"[0-9]{1,20}", capacity) or not re.fullmatch(r"[0-9]{1,20}", usage):
                        raise invalid_response()
                    total += max(0, int(capacity) - int(usage))
                    seen.add(package_id)
            offset += len(packages)
            if offset >= count:
                return total
            if not packages:
                raise invalid_response()

    def pending_orders(self):
        cursor = None
        seen_cursors = set()
        orders: dict[str, PendingOrder] = {}
        while True:
            body = {"order_state": 1, "page_size": 100}
            if cursor:
                body["last_index"] = cursor
            page = self._call("pending_orders", "/wxa/sec/order/get_order_list", body=body)
            has_more = page.get("has_more")
            rows = page.get("order_list", [])
            if type(has_more) is not bool or not isinstance(rows, list):
                raise invalid_response()
            for row in rows:
                if not isinstance(row, dict) or type(row.get("order_state")) is not int or row["order_state"] != 1:
                    raise invalid_response()
                transaction_id = row.get("transaction_id")
                if not isinstance(transaction_id, str) or not transaction_id.strip() or len(transaction_id) > 64:
                    raise invalid_response()
                openid = row.get("openid")
                if transaction_id not in orders or not orders[transaction_id].openid:
                    orders[transaction_id] = PendingOrder(transaction_id, openid if isinstance(openid, str) and openid.strip() else None)
            if not has_more:
                return orders.values()
            cursor = page.get("last_index")
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise invalid_response()
            seen_cursors.add(cursor)

    def report_shipping(self, order, description) -> tuple[str, WechatError | None]:
        if order.openid is None:
            return "failed", WechatError("WECHAT_PAYER_MISSING", "订单缺少付款人标识")
        try:
            self._call("report_shipping", "/wxa/sec/order/upload_shipping_info", body={
                "order_key": {"order_number_type": 2, "transaction_id": order.transaction_id},
                "delivery_mode": 1, "logistics_type": 2,
                "shipping_list": [{"item_desc": description}],
                "upload_time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "payer": {"openid": order.openid},
            })
        except WechatError as exc:
            if not exc.uncertain and exc.code != "WECHAT_INVALID_RESPONSE":
                return "failed", exc
            if not self.shipping_confirmed(order.transaction_id):
                return "unconfirmed", exc
        return "succeeded", None

    def order_status(self, transaction_id):
        payload = self._call("check_shipping", "/wxa/sec/order/get_order", body={"transaction_id": transaction_id})
        order = payload.get("order")
        if not isinstance(order, dict) or order.get("transaction_id") != transaction_id:
            raise invalid_response()
        state, shipping = order.get("order_state"), order.get("shipping")
        if type(state) is not int or state not in (1, 2, 3, 4, 5):
            raise invalid_response()
        confirmed = state in (2, 3, 4) or (isinstance(shipping, dict) and shipping.get("finish_shipping") is True)
        return state, confirmed

    def shipping_confirmed(self, transaction_id):
        try:
            _, confirmed = self.order_status(transaction_id)
            return confirmed
        except WechatError:
            return False


def client_for(app, settings, request_id):
    return WechatClient(app.appid, app.token_mode, decrypt_credentials(settings, app), request_id)
