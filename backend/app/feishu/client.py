from contextlib import contextmanager
from copy import copy
import json
import time
from urllib.parse import quote

import httpx

from .initialization_requests import OPERATIONS, FeishuRequestFailure, InitializationRequests
from .sync_diagnostics import current_sync


class FeishuClient:
    """自建应用；只暴露脱敏错误，不记录响应正文或凭据。"""
    def __init__(self, app_id, app_secret, http=None):
        self.app_id, self.app_secret = app_id, app_secret
        self.http = http or httpx.Client(timeout=20, follow_redirects=False)
        self.tokens = {}
        self.tenant_cache = None
        self.initialization_requests = None

    @classmethod
    def from_settings(cls, settings, sessions, http=None):
        from .tenant_tokens import TenantTokenCache
        secret = settings.feishu_app_secret.get_secret_value()
        client = cls(settings.feishu_app_id, secret, http)
        client.tenant_cache = TenantTokenCache(sessions, settings.agent_environment, settings.feishu_app_id,
                                              settings.feishu_tenant_key, secret)
        return client

    @contextmanager
    def for_initialization(self, job_id, check_lease, *, transport=None):
        with InitializationRequests.open(job_id, check_lease, transport) as requests:
            client = copy(self)
            client.initialization_requests = requests
            yield client

    def _send(self, method, path, token, **kwargs):
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        return self.http.request(method, 'https://open.feishu.cn/open-apis/' + path, headers=headers, **kwargs)

    def _request(self, method, path, token=None, *, operation=None, **kwargs):
        if operation and self.initialization_requests:
            return self.initialization_requests.request(operation, method, path, token, **kwargs)
        diagnostics = current_sync.get() if operation in OPERATIONS else None
        started = time.monotonic()
        response = None
        try:
            response = self._send(method, path, token, **kwargs)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            response = exc.response
            payload = None
            if diagnostics or response.status_code == 400:
                try:
                    payload = response.json()
                except (ValueError, TypeError):
                    pass
            permission = response.status_code == 400 and isinstance(payload, dict) and payload.get('code') == 99991672
            code = 'FEISHU_PERMISSION_REQUIRED' if permission else 'FEISHU_UNAVAILABLE'
            if diagnostics:
                diagnostics.record(operation, method, started, response, payload)
                diagnostics.failed(code, 'HTTPStatusError')
            raise RuntimeError(code) from None
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError) as exc:
            if diagnostics:
                diagnostics.record(operation, method, started, response, None)
                diagnostics.failed('FEISHU_UNAVAILABLE', type(exc).__name__)
            raise RuntimeError('FEISHU_UNAVAILABLE') from None
        if diagnostics:
            diagnostics.record(operation, method, started, response, payload)
        if not isinstance(payload, dict):
            raise self._invalid_response('FEISHU_UNAVAILABLE', '响应格式异常')
        if payload.get('code') != 0:
            if diagnostics:
                diagnostics.failed('FEISHU_API_ERROR', 'FeishuAPIError')
            raise RuntimeError('FEISHU_API_ERROR')
        return payload

    def _invalid_response(self, code, reason):
        if self.initialization_requests:
            return FeishuRequestFailure(code, reason, exception_type='InvalidResponse',
                                        **self.initialization_requests.last_response)
        diagnostics = current_sync.get()
        if diagnostics:
            diagnostics.failed(code, 'InvalidResponse')
        return RuntimeError(code)

    def _token(self, kind):
        if kind == 'tenant' and self.tenant_cache is not None:
            return self.tenant_cache.get(lambda: self._fetch_token(kind))
        cached = self.tokens.get(kind)
        if cached and cached[1] > time.monotonic():
            return cached[0]
        token, lifetime = self._fetch_token(kind)
        self.tokens[kind] = (token, time.monotonic() + (max(0, lifetime - 120) if kind == 'app' else lifetime))
        return token

    def _fetch_token(self, kind):
        data = self._request('POST', f'auth/v3/{kind}_access_token/internal',
                             operation='tenant_token' if kind == 'tenant' else None,
                             json={'app_id': self.app_id, 'app_secret': self.app_secret})
        token = data.get(f'{kind}_access_token')
        if not isinstance(token, str) or not token:
            raise self._invalid_response('FEISHU_TOKEN_MISSING', '响应缺少有效令牌')
        try:
            lifetime = int(data.get('expire', 0))
        except (TypeError, ValueError, OverflowError):
            raise self._invalid_response('FEISHU_API_ERROR', '令牌有效期格式异常') from None
        if lifetime <= 0:
            raise self._invalid_response('FEISHU_API_ERROR', '令牌有效期无效')
        return token, lifetime

    def login(self, code):
        data = self._request('POST', 'authen/v1/oidc/access_token', self._token('app'), json={'grant_type': 'authorization_code', 'code': code}).get('data', {})
        if not data.get('access_token'):
            raise RuntimeError('FEISHU_TOKEN_MISSING')
        return self._request('GET', 'authen/v1/user_info', data['access_token']).get('data', {})

    def pages(self, resource, **params):
        identifier = params.pop('department_id', None)
        path = {'scopes': 'scopes', 'users': 'users/find_by_department', 'custom_attrs': 'custom_attrs', 'children': f'departments/{quote(str(identifier), safe="")}/children'}[resource]
        query = {'user_id_type': 'user_id', 'department_id_type': 'open_department_id', 'page_size': 50, **params}
        if resource == 'custom_attrs':
            query = {'page_size': 100, **params}
        if resource == 'users':
            query['department_id'] = identifier
        if resource == 'children':
            query['fetch_child'] = 'false'
        seen = set()
        while True:
            data = self._request('GET', 'contact/v3/' + path, self._token('tenant'), operation=resource, params=query).get('data')
            if not isinstance(data, dict) or not isinstance(data.get('has_more'), bool):
                raise self._invalid_response('INVALID_PAGINATION', '分页响应格式异常')
            token = data.get('page_token')
            if data['has_more'] and (not isinstance(token, str) or not token or token in seen):
                raise self._invalid_response('INVALID_PAGINATION', '分页令牌缺失或重复')
            yield data
            if not data['has_more']:
                break
            seen.add(token)
            query['page_token'] = token

    def detail(self, kind, identifier):
        resource = 'users' if kind == 'user' else 'departments'
        path = f'contact/v3/{resource}/{quote(identifier, safe="")}'
        params = {'user_id_type': 'user_id', 'department_id_type': 'open_department_id'}
        token = self._token('tenant')
        diagnostics = current_sync.get()
        if kind == 'user' and diagnostics and diagnostics.check_lease and not self.initialization_requests:
            return diagnostics.read_user(
                lambda timeout: self._send('GET', path, token, params=params, timeout=timeout), identifier)
        payload = self._request('GET', path, token, operation=kind, params=params)
        data = payload['data'].get(kind) if isinstance(payload.get('data'), dict) else None
        if not isinstance(data, dict):
            raise self._invalid_response('FEISHU_DETAIL_MISSING', '响应缺少详情')
        if data.get('user_id' if kind == 'user' else 'open_department_id') != identifier:
            raise self._invalid_response('FEISHU_ID_MISMATCH', '详情标识不一致')
        return data

    def bot_groups(self):
        """仅枚举机器人已加入的群，拒绝残缺或循环分页。"""
        groups, seen = {}, set()
        params = {'page_size': 100}
        while True:
            page = self._request('GET', 'im/v1/chats', self._token('tenant'), params=params).get('data')
            if not isinstance(page, dict) or not isinstance(page.get('items'), list):
                raise RuntimeError('FEISHU_CHAT_LIST_INVALID')
            for chat in page['items']:
                if isinstance(chat, dict) and chat.get('chat_id') and chat.get('name'):
                    groups[chat['chat_id']] = chat['name']
            if not page.get('has_more'):
                return groups
            token = page.get('page_token')
            if not token or token in seen:
                raise RuntimeError('FEISHU_CHAT_LIST_INVALID')
            seen.add(token)
            params = {**params, 'page_token': token}

    def upload_message_image(self, png):
        payload = self._request('POST', 'im/v1/images', self._token('tenant'),
                                data={'image_type': 'message'},
                                files={'image': ('preview.png', png, 'image/png')})
        key = (payload.get('data') or {}).get('image_key')
        if not isinstance(key, str) or not key.strip():
            raise RuntimeError('FEISHU_IMAGE_UNCONFIRMED')
        return key

    def send_group_card(self, chat_id, card, event_id):
        payload = self._request('POST', 'im/v1/messages', self._token('tenant'),
                                params={'receive_id_type': 'chat_id'},
                                json={'receive_id': chat_id, 'msg_type': 'interactive', 'uuid': event_id,
                                      'content': json.dumps(card, ensure_ascii=False)})
        if not (payload.get('data') or {}).get('message_id'):
            raise RuntimeError('FEISHU_MESSAGE_UNCONFIRMED')

    def chat(self, identifier):
        data = self._request('GET', f'im/v1/chats/{quote(identifier, safe="")}',
                             self._token('tenant'), params={'user_id_type': 'user_id'}).get('data')
        if not isinstance(data, dict):
            raise RuntimeError('FEISHU_CHAT_MISSING')
        return data
