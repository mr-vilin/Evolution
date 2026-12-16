"""普通组织同步的请求诊断。只保留当前尝试内最近一次请求的白名单字段。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import logging
import time

from .initialization_requests import OPERATIONS, correlation_id, retry_after, suppress_transport_logs


logger = logging.getLogger(__name__)


@dataclass
class SyncDiagnostics:
    job_id: str
    attempt: int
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
            logger.warning('feishu.request_failed %s', json.dumps({
                'job_id': self.job_id, 'attempt': self.attempt, **self.last_response,
                'error_code': code, 'exception_type': exception_type,
            }))


current_sync: ContextVar[SyncDiagnostics | None] = ContextVar('feishu_sync', default=None)


@contextmanager
def sync_diagnostics(job_id, attempt):
    with suppress_transport_logs():
        token = current_sync.set(SyncDiagnostics(job_id, attempt))
        try:
            yield
        finally:
            current_sync.reset(token)
