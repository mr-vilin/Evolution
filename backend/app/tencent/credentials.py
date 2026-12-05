"""账号凭据只在登记、轮换和服务端调用腾讯云时使用原值。"""
import json
from typing import Annotated

from cryptography.fernet import Fernet, InvalidToken
from pydantic import AfterValidator, BaseModel, ConfigDict, SecretStr

from .errors import TencentError


def validate_secret(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not 9 <= len(raw) <= 256 or not raw.isascii() or not raw.isprintable() or ' ' in raw or '*' in raw:
        raise ValueError('请输入完整的腾讯云凭据')
    return value


SecretValue = Annotated[SecretStr, AfterValidator(validate_secret)]


class Credential(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, hide_input_in_errors=True)
    secret_id: SecretValue
    secret_key: SecretValue


def credential_cipher(settings):
    key = settings.tencent_credential_encryption_key
    try:
        return Fernet(key.get_secret_value() if key else b'')
    except (ValueError, TypeError):
        raise TencentError('TENCENT_CREDENTIAL_KEY_INVALID', '腾讯云凭据加密密钥未配置或格式无效', 503) from None


def store_credential(account, credential, settings):
    secret_id = credential.secret_id.get_secret_value()
    secret_key = credential.secret_key.get_secret_value()
    payload = json.dumps({'uin': account.uin, 'secret_id': secret_id, 'secret_key': secret_key}).encode()
    account.credential_ciphertext = credential_cipher(settings).encrypt(payload).decode('ascii')
    account.secret_id_masked = secret_id[:4] + '****' + secret_id[-4:]
    account.secret_key_masked = secret_key[:4] + '****' + secret_key[-4:]


def load_credential(account, settings):
    cipher = credential_cipher(settings)
    try:
        payload = json.loads(cipher.decrypt(account.credential_ciphertext or b''))
        if payload.pop('uin') != account.uin:
            raise ValueError()
        return Credential.model_validate(payload)
    except (InvalidToken, KeyError, ValueError, TypeError):
        raise TencentError('TENCENT_CREDENTIAL_UNAVAILABLE', '账号凭据无法解密，请核对加密密钥或在维护账号中重新填写凭据', 503) from None
