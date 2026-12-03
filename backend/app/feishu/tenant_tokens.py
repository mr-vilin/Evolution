"""用同一环境的数据库事务协调各进程首次取令牌及到期刷新。"""
import base64
import hashlib
import hmac
import json
import time

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.persistence.models import TenantToken


class TenantTokenCache:
    def __init__(self, sessions, environment, app_id, tenant_key, secret):
        self.sessions = sessions
        identity = json.dumps([environment, app_id, tenant_key], separators=(',', ':')).encode()
        self.scope = hashlib.sha256(identity).hexdigest()
        key = hmac.digest(secret.encode(), b'evolution-tenant-token:' + identity, 'sha256')
        self.cipher = Fernet(base64.urlsafe_b64encode(key))

    def _valid(self, row):
        if row and row.ciphertext and row.expires_at > time.time():
            try:
                return self.cipher.decrypt(row.ciphertext.encode()).decode()
            except InvalidToken:
                # 应用密钥轮换后，持锁重新获取。
                return None
        return None

    def get(self, fetch):
        with self.sessions.begin() as db:
            token = self._valid(db.get(TenantToken, self.scope))
            if token:
                return token
        with self.sessions.begin() as db:
            if db.get_bind().dialect.name == 'sqlite':
                statement = sqlite_insert(TenantToken).values(scope=self.scope).on_conflict_do_nothing()
            else:
                statement = insert(TenantToken).values(scope=self.scope)
                statement = statement.on_duplicate_key_update(scope=statement.inserted.scope)
            db.execute(statement)
            row = db.scalar(select(TenantToken).where(TenantToken.scope == self.scope).with_for_update())
            token = self._valid(row)
            if token:
                return token
            started = int(time.time())
            token, lifetime = fetch()
            row.ciphertext = self.cipher.encrypt(token.encode()).decode()
            row.expires_at = started + lifetime
            return token
