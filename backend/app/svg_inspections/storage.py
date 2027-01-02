"""COS XML API：只访问当前 SVG 环境目录内的收件文件。"""
import base64
import hashlib
import hmac
import logging
import re
import time
from urllib.parse import quote

import httpx

log = logging.getLogger('uvicorn.error.evolution.svg')
LEGACY_PREFIX = {'evolution/test': 'svg-inspections/test', 'evolution/prod': 'svg-inspections/production'}
OBJECT_KEY = re.compile(
    r'(?P<prefix>[a-z-]+/[a-z]+)/[0-9]{4}/[0-9]{2}/[0-9]{2}/[0-9]+/[a-f0-9]{32}/'
    r'(?P<file>original\.svg|preview\.png|reference\.(?:png|jpg))'
)


class StorageError(Exception):
    """只传递固定错误文案，不传播 URL、签名或服务商原文。"""


class Storage:
    def __init__(self, settings):
        self.settings = settings

    def _request(self, method, path, body=None, content_type=None, *, create_only=False):
        cfg = self.settings
        if not (cfg.svg_cos_secret_id and cfg.svg_cos_secret_key
                and re.fullmatch('[a-z0-9-]+-[0-9]+', cfg.svg_cos_bucket)
                and re.fullmatch('[a-z0-9-]+', cfg.svg_cos_region)):
            raise StorageError('未配置 SVG 私有存储')
        if cfg.svg_cos_prefix not in LEGACY_PREFIX:
            raise StorageError('未配置 SVG 存储目录')
        key = OBJECT_KEY.fullmatch(path)
        if not key:
            raise StorageError('对象路径无效')
        # 旧版收件保留原路径，只允许同环境读取和补发缺失的预览。
        if key['prefix'] != cfg.svg_cos_prefix:
            legacy_allowed = method == 'GET' or (create_only and key['file'] == 'preview.png')
            if not legacy_allowed or key['prefix'] != LEGACY_PREFIX[cfg.svg_cos_prefix]:
                raise StorageError('对象路径无效')
        host = f'{cfg.svg_cos_bucket}.cos.{cfg.svg_cos_region}.myqcloud.com'
        headers = {'host': host}
        if create_only:
            headers['x-cos-forbid-overwrite'] = 'true'
        if body is not None:
            headers.update({'content-type': content_type,
                            'content-md5': base64.b64encode(hashlib.md5(body, usedforsecurity=False).digest()).decode()})
        # https://cloud.tencent.com/document/product/436/7778
        now = int(time.time())
        period = f'{now - 60};{now + 300}'
        names = ';'.join(sorted(headers))
        canonical = '&'.join(k + '=' + quote(headers[k], safe='') for k in sorted(headers))
        http_string = f'{method.lower()}\n/{path}\n\n{canonical}\n'
        digest = hashlib.sha1(http_string.encode()).hexdigest()
        sign_key = hmac.new(cfg.svg_cos_secret_key.get_secret_value().encode(), period.encode(), 'sha1').hexdigest()
        signature = hmac.new(sign_key.encode(), f'sha1\n{period}\n{digest}\n'.encode(), 'sha1').hexdigest()
        headers['authorization'] = (
            f'q-sign-algorithm=sha1&q-ak={cfg.svg_cos_secret_id.get_secret_value()}&q-sign-time={period}'
            f'&q-key-time={period}&q-header-list={names}&q-url-param-list=&q-signature={signature}')
        try:
            with httpx.Client(timeout=httpx.Timeout(15, connect=4), trust_env=False) as client:
                response = client.request(method, f'https://{host}/{path}', headers=headers, content=body)
                if create_only and response.status_code == 409:
                    return None
                response.raise_for_status()
                return response.content
        except httpx.HTTPError as exc:
            log.warning('svg.cos.error method=%s type=%s status=%s', method, type(exc).__name__,
                        getattr(getattr(exc, 'response', None), 'status_code', None))
            raise StorageError('对象存储暂时不可用') from None

    def put(self, path, body, content_type):
        self._request('PUT', path, body, content_type)

    def get(self, path):
        return self._request('GET', path)

    def publish_preview(self, path, png):
        # 不覆盖已送检画面。崩溃接管或并发写冲突时沿用同一原件已生成的 PNG。
        if self._request('PUT', path, png, 'image/png', create_only=True) is None:
            return self.get(path)
        return png


def reference_path(row):
    return row.object_prefix + ('reference.png' if row.reference_type == 'image/png' else 'reference.jpg')
