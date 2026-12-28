"""普通组织同步的请求诊断。仅记录失败和重试恢复，不记录实际 URL、成员标识或报文。"""
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import time
import uuid

import httpx

from .initialization_requests import (
    BUDGET_SECONDS, MAX_ATTEMPTS, OPERATIONS, FeishuRequestFailure, correlation_id,
    decode_response, retry_after, retry_delay, suppress_transport_logs, transport_failure,
)


logger = logging.getLogger(__name__)


class UserDetailFailure(RuntimeError):
    """只向任务结果传递本地生成的安全摘要，保留原有错误码。"""

    def __init__(self, failure, details, count, trace_id, budget_exceeded):
        super().__init__(str(failure))
        parts = [failure.reason]
        if details['http_status'] is not None:
            parts.append(f"HTTP {details['http_status']}")
        if details['feishu_code']:
            parts.append(f"飞书错误码 {details['feishu_code']}")
        if details['retry_after_s'] is not None:
            parts.append(f"飞书建议等待 {details['retry_after_s']:g} 秒")
        if budget_exceeded:
            parts.append('剩余时间不足以继续重试')
        self.message = f"读取飞书员工详情失败（{'，'.join(parts)}），共尝试 {count} 次。诊断编号 {trace_id}"


@dataclass
class SyncDiagnostics:
    job_id: str | None
    attempt: int
    check_lease: Callable[[], None] | None = None
    persist: Callable[[dict], None] | None = None
    last_response: dict | None = None

    def record(self, operation, method, started, response, payload):
        code = payload.get('code') if isinstance(payload, dict) else None
        headers = response.headers if response is not None else {}
        self.last_response = {
            'operation': operation, 'endpoint': OPERATIONS[operation][1], 'method': method,
            'elapsed_ms': round((time.monotonic() - started) * 1000),
            'http_status': response.status_code if response is not None else None,
            'feishu_code': code if type(code) is int else None,
            'request_id': correlation_id(headers, 'X-Request-Id'),
            'log_id': correlation_id(headers, 'X-Tt-Logid'),
            'retry_after_s': retry_after(headers),
        }

    def failed(self, code, exception_type):
        if self.last_response:
            self._emit('failed', uuid.uuid4().hex, 1, error_code=code, exception_type=exception_type)

    def _emit(self, outcome, trace_id, count, **fields):
        event = {
            'job_id': self.job_id, 'attempt': self.attempt, 'trace_id': trace_id,
            'request_attempt': count, 'outcome': outcome,
            'observed_at': datetime.now(timezone.utc).isoformat(),
            **self.last_response, **fields,
        }
        logger.log(logging.INFO if outcome == 'recovered' else logging.WARNING,
                   'feishu.request_%s %s', outcome, json.dumps(event, ensure_ascii=False))
        if self.persist:
            try:
                self.persist(event)
            except Exception as exc:
                # 诊断写入失败不能触发业务重放；数据库异常正文可能含 SQL 参数。
                logger.error('feishu.diagnostic_write_failed trace_id=%s exception_type=%s',
                             trace_id, type(exc).__name__)

    def read_user(self, send: Callable[[float], httpx.Response], identifier: str) -> dict:
        """只重试同一员工的 GET。每次请求独立计时，等待和后续尝试共享预算。"""
        trace_id = uuid.uuid4().hex
        deadline = time.monotonic() + BUDGET_SECONDS
        count = 0
        while count < MAX_ATTEMPTS:
            started = time.monotonic()
            if count and started >= deadline:
                exhausted = True
                break
            count += 1
            response = payload = None
            try:
                response = send(min(20, deadline - started))
                payload = decode_response(response)
                data = payload.get('data')
                user = data.get('user') if isinstance(data, dict) else None
                if not isinstance(user, dict):
                    raise FeishuRequestFailure('FEISHU_DETAIL_MISSING', '响应缺少详情', exception_type='InvalidResponse')
                if user.get('user_id') != identifier:
                    raise FeishuRequestFailure('FEISHU_ID_MISMATCH', '详情标识不一致', exception_type='InvalidResponse')
            except FeishuRequestFailure as exc:
                failure = exc
            except (httpx.HTTPError, TimeoutError) as exc:
                failure = transport_failure(exc)
            else:
                self.record('user', 'GET', started, response, payload)
                if count > 1:
                    self._emit('recovered', trace_id, count)
                return user

            self.record('user', 'GET', started, response, payload)
            # 解码失败时没有返回 payload，仍需保留已通过整数校验的平台错误码。
            if payload is None:
                self.last_response['feishu_code'] = failure.fields.get('feishu_code')
            delay = retry_delay(failure, count) if failure.retryable and count < MAX_ATTEMPTS else None
            exhausted = delay is not None and time.monotonic() + delay >= deadline
            retry = delay is not None and not exhausted
            self._emit('retry' if retry else 'failed', trace_id, count,
                       error_code=str(failure), reason=failure.reason, delay_s=delay if retry else None,
                       exception_type=failure.fields['exception_type'], budget_exceeded=exhausted)
            if not retry:
                break
            if delay and time.monotonic() + delay >= deadline:
                exhausted = True
                break
            if delay:
                time.sleep(delay)
            self.check_lease()
        raise UserDetailFailure(failure, self.last_response, count, trace_id, exhausted) from None


current_sync: ContextVar[SyncDiagnostics | None] = ContextVar('feishu_sync', default=None)


@contextmanager
def sync_diagnostics(job_id, attempt, *, check_lease=None, persist=None):
    with suppress_transport_logs():
        token = current_sync.set(SyncDiagnostics(job_id, attempt, check_lease, persist))
        try:
            yield
        finally:
            current_sync.reset(token)
