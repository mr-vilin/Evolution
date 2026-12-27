"""初始化 worker 的飞书读取策略及普通同步共用的响应分类、退避与脱敏工具。"""
import asyncio
import json
import logging
import random
import re
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx


logger = logging.getLogger(__name__)
BUDGET_SECONDS = 60
MAX_ATTEMPTS = 3
OPERATIONS = {
    'tenant_token': ('获取租户令牌', 'auth/v3/tenant_access_token/internal'),
    'scopes': ('读取通讯录权限范围', 'contact/v3/scopes'),
    'custom_attrs': ('读取自定义字段定义', 'contact/v3/custom_attrs'),
    'children': ('读取子部门列表', 'contact/v3/departments/{department_id}/children'),
    'users': ('读取部门成员列表', 'contact/v3/users/find_by_department'),
    'department': ('读取部门详情', 'contact/v3/departments/{department_id}'),
    'user': ('读取人员详情', 'contact/v3/users/{user_id}'),
}


def retry_after(headers):
    delays = []
    for name in ('Retry-After', 'X-Ogw-Ratelimit-Reset'):
        value = headers.get(name, '').strip()
        if re.fullmatch(r'[0-9]{1,18}', value):
            delays.append(int(value))
        elif name == 'Retry-After' and value:
            try:
                delays.append(max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()))
            except (OverflowError, TypeError, ValueError):
                pass
    return max(delays, default=None)


def correlation_id(headers, name):
    value = headers.get(name, '')
    return value if re.fullmatch(r'[A-Za-z0-9._-]{1,128}', value) else None


class FeishuRequestFailure(RuntimeError):
    def __init__(self, code, reason, retryable=False, **fields):
        super().__init__(code)
        self.reason = reason
        self.retryable = retryable
        self.fields = fields

    def summary(self, departments, employees):
        fields = self.fields
        details = [self.reason]
        if fields.get('http_status') is not None:
            details.append(f"HTTP {fields['http_status']}")
        if fields.get('feishu_code'):
            details.append(f"飞书错误码 {fields['feishu_code']}")
        if fields.get('retry_after_s') is not None:
            details.append(f"建议等待 {fields['retry_after_s']:g} 秒")
        return (f"{OPERATIONS[fields['operation']][0]}失败（{'，'.join(details)}），"
                f"共尝试 {fields['attempt']} 次。已完成 {departments} 个部门、{employees} 个人员详情。")


def decode_response(response):
    try:
        payload = response.json()
    except (ValueError, UnicodeError):
        payload = None
    code = payload.get('code') if isinstance(payload, dict) else None
    code = code if type(code) is int else None
    if response.is_success and code == 0:
        return payload
    status = response.status_code
    fields = dict(http_status=status, feishu_code=code,
                  request_id=correlation_id(response.headers, 'X-Request-Id'),
                  log_id=correlation_id(response.headers, 'X-Tt-Logid'),
                  retry_after_s=retry_after(response.headers),
                  exception_type='HTTPStatusError' if not response.is_success else 'FeishuAPIError')
    if code == 99991672:
        raise FeishuRequestFailure('FEISHU_PERMISSION_REQUIRED', '缺少接口权限', **fields)
    if code == 99991403:
        raise FeishuRequestFailure('FEISHU_API_ERROR', '应用调用额度已耗尽', **fields)
    if code == 99991400 or status == 429:
        raise FeishuRequestFailure('FEISHU_UNAVAILABLE', '接口限流', True, **fields)
    if status in (500, 502, 503, 504):
        raise FeishuRequestFailure('FEISHU_UNAVAILABLE', '飞书服务暂时异常', True, **fields)
    if response.is_success and code is None:
        fields['exception_type'] = 'InvalidResponse'
        raise FeishuRequestFailure('FEISHU_UNAVAILABLE', '响应格式异常', **fields)
    raise FeishuRequestFailure('FEISHU_API_ERROR', '接口拒绝请求', **fields)


def transport_failure(exc):
    transient = isinstance(exc, (httpx.TimeoutException, httpx.NetworkError,
                                 httpx.RemoteProtocolError, TimeoutError))
    reason = '请求超时' if isinstance(exc, (httpx.TimeoutException, TimeoutError)) else '网络连接异常'
    return FeishuRequestFailure('FEISHU_UNAVAILABLE', reason, transient, exception_type=type(exc).__name__)


def retry_delay(failure, attempt):
    delay = failure.fields.get('retry_after_s')
    return delay if delay is not None else 2 ** (attempt - 1) + random.uniform(0, 0.25)


@contextmanager
def suppress_transport_logs():
    # HTTPX 请求行包含完整 URL，httpcore 调试事件也可能带有报头。仅过滤当前采集线程。
    thread_id = threading.get_ident()

    def other_thread(record):
        return record.thread != thread_id

    with ExitStack() as stack:
        for name in ('httpx', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2',
                     'httpcore.proxy', 'httpcore.socks'):
            transport_logger = logging.getLogger(name)
            transport_logger.addFilter(other_thread)
            stack.callback(transport_logger.removeFilter, other_thread)
        yield


class InitializationRequests:
    def __init__(self, job_id, check_lease, runner, http):
        self.job_id = job_id
        self.check_lease = check_lease
        self.runner = runner
        self.http = http
        self.last_response = {}

    @classmethod
    @contextmanager
    def open(cls, job_id, check_lease, transport):
        with suppress_transport_logs(), asyncio.Runner() as runner:
            http = httpx.AsyncClient(transport=transport, timeout=20, follow_redirects=False)
            try:
                yield cls(job_id, check_lease, runner, http)
            finally:
                runner.run(http.aclose())

    async def _send(self, method, path, token, remaining, kwargs):
        async with asyncio.timeout(remaining):
            response = await self.http.request(
                method, 'https://open.feishu.cn/open-apis/' + path,
                headers={'Authorization': 'Bearer ' + token} if token else {},
                timeout=min(20, remaining), **kwargs)
            return response

    def request(self, operation, method, path, token, **kwargs):
        started = time.monotonic()
        deadline = started + BUDGET_SECONDS
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            if attempt:
                self.check_lease()
            remaining = deadline - time.monotonic()
            if attempt and remaining <= 0:
                break
            attempt += 1
            try:
                response = self.runner.run(self._send(method, path, token, remaining, kwargs))
                payload = decode_response(response)
                self.last_response = dict(job_id=self.job_id, method=method, operation=operation,
                                          endpoint=OPERATIONS[operation][1], attempt=attempt,
                                          http_status=response.status_code, feishu_code=0,
                                          request_id=correlation_id(response.headers, 'X-Request-Id'),
                                          log_id=correlation_id(response.headers, 'X-Tt-Logid'),
                                          elapsed_ms=round((time.monotonic() - started) * 1000))
                return payload
            except FeishuRequestFailure as exc:
                failure = exc
            except (httpx.HTTPError, TimeoutError) as exc:
                failure = transport_failure(exc)
            failure.fields.update(job_id=self.job_id, method=method, operation=operation,
                                  endpoint=OPERATIONS[operation][1], attempt=attempt,
                                  elapsed_ms=round((time.monotonic() - started) * 1000))
            delay = retry_delay(failure, attempt)
            if not failure.retryable or attempt == MAX_ATTEMPTS or delay >= deadline - time.monotonic():
                break
            logger.warning('feishu.request_retry %s', json.dumps({**failure.fields, 'delay_s': delay}))
            time.sleep(delay)
        raise failure from None
