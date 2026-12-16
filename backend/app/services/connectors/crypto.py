"""连接器凭据对称认证加密（Encrypt-then-MAC）与 API 脱敏工具。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.config import Settings

_TOKEN_PREFIX = "enc:v1:"
_NONCE_LEN = 16
_MAC_LEN = 32


class ConnectorCryptoError(ValueError):
    """凭据加密或解密校验失败。"""


def _derive_keys(settings: Settings) -> tuple[bytes, bytes]:
    raw_master = str(getattr(settings, "connector_secret_key", "") or "").strip()
    if raw_master:
        master = hashlib.sha256(raw_master.encode("utf-8")).digest()
    else:
        jwt_secret = str(getattr(settings, "jwt_secret_key", "") or "").strip()
        if not jwt_secret:
            raise ConnectorCryptoError("缺少连接器加密主密钥配置")
        master = hmac.new(
            jwt_secret.encode("utf-8"),
            b"langchainRag:connector_master_key:v1",
            hashlib.sha256,
        ).digest()
    enc_key = hmac.new(master, b"enc:v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"mac:v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    generated = 0
    while generated < length:
        block = hmac.new(
            enc_key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        blocks.append(block)
        generated += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def _xor_bytes(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream, strict=True))


def encrypt_secrets(secrets_map: Mapping[str, Any] | None, *, settings: Settings) -> str | None:
    """将凭据字典序列化并执行 Encrypt-then-MAC 加密；空字典返回 None。"""
    if not secrets_map:
        return None
    clean = {str(k): v for k, v in secrets_map.items() if v is not None and v != ""}
    if not clean:
        return None
    plaintext = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    enc_key, mac_key = _derive_keys(settings)
    nonce = secrets.token_bytes(_NONCE_LEN)
    ciphertext = _xor_bytes(plaintext, _keystream(enc_key, nonce, len(plaintext)))
    mac = hmac.new(mac_key, b"enc:v1:" + nonce + ciphertext, hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(nonce + mac + ciphertext).decode("ascii")
    return f"{_TOKEN_PREFIX}{encoded}"


def decrypt_secrets(token: str | None, *, settings: Settings) -> dict[str, Any]:
    """解密并校验连接器凭据；空值返回空字典，篡改或格式错误抛出 ConnectorCryptoError。"""
    if not token:
        return {}
    if not token.startswith(_TOKEN_PREFIX):
        raise ConnectorCryptoError("不支持的连接器凭据密文格式")
    raw_b64 = token[len(_TOKEN_PREFIX) :]
    try:
        payload = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
    except Exception as exc:
        raise ConnectorCryptoError("连接器凭据 Base64 解码失败") from exc
    if len(payload) < _NONCE_LEN + _MAC_LEN:
        raise ConnectorCryptoError("连接器凭据密文长度无效")
    nonce = payload[:_NONCE_LEN]
    mac = payload[_NONCE_LEN : _NONCE_LEN + _MAC_LEN]
    ciphertext = payload[_NONCE_LEN + _MAC_LEN :]
    enc_key, mac_key = _derive_keys(settings)
    expected_mac = hmac.new(mac_key, b"enc:v1:" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_mac, mac):
        raise ConnectorCryptoError("连接器凭据校验失败或已被篡改")
    plaintext = _xor_bytes(ciphertext, _keystream(enc_key, nonce, len(ciphertext)))
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise ConnectorCryptoError("连接器凭据反序列化失败") from exc
    if not isinstance(parsed, dict):
        raise ConnectorCryptoError("连接器凭据结构必须是对象")
    return parsed


def mask_secret_value(value: str) -> str:
    """统一脱敏掩码：长度 <= 4 返回 ****，否则保留末 4 位。"""
    if len(value) <= 4:
        return "****"
    return f"****{value[-4:]}"


def mask_secrets(secrets_map: Mapping[str, Any] | None) -> dict[str, Any]:
    """生成用于 API 响应的安全脱敏凭据字典。"""
    if not secrets_map:
        return {}
    masked: dict[str, Any] = {}
    for key, val in secrets_map.items():
        if isinstance(val, Mapping):
            masked[str(key)] = {
                str(sub_k): mask_secret_value(str(sub_v))
                for sub_k, sub_v in val.items()
                if sub_v is not None and str(sub_v) != ""
            }
        elif val is not None and str(val) != "":
            masked[str(key)] = mask_secret_value(str(val))
    return masked


def _is_masked_placeholder(incoming_str: str, existing_val: Any) -> bool:
    if incoming_str == "":
        return True
    if existing_val is None:
        return False
    return incoming_str == mask_secret_value(str(existing_val))


def merge_secrets_update(
    existing: Mapping[str, Any],
    incoming: Mapping[str, Any] | None,
    *,
    clear_keys: Sequence[str] = (),
) -> dict[str, Any]:
    """合并更新凭据：省略/空值/掩码占位保留旧值，新明文覆盖，clear_keys 显式清除。"""
    merged: dict[str, Any] = dict(existing)
    if incoming is not None:
        for key, val in incoming.items():
            s_key = str(key)
            if val is None:
                merged.pop(s_key, None)
                continue
            if isinstance(val, Mapping):
                old_nested = merged.get(s_key)
                next_nested: dict[str, Any] = (
                    dict(old_nested) if isinstance(old_nested, Mapping) else {}
                )
                for sub_k, sub_v in val.items():
                    s_sub_k = str(sub_k)
                    if sub_v is None:
                        next_nested.pop(s_sub_k, None)
                    else:
                        sub_str = str(sub_v)
                        if _is_masked_placeholder(sub_str, next_nested.get(s_sub_k)):
                            continue
                        next_nested[s_sub_k] = sub_str
                if next_nested:
                    merged[s_key] = next_nested
                else:
                    merged.pop(s_key, None)
                continue
            val_str = str(val)
            if _is_masked_placeholder(val_str, merged.get(s_key)):
                continue
            merged[s_key] = val_str

    for ck in clear_keys:
        merged.pop(str(ck), None)
    return merged
