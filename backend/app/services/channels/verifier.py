"""IM Channels（飞书 / 企业微信 / 钉钉）Webhook 验签与防重放守卫。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time
from collections.abc import Mapping


class ChannelAuthError(PermissionError):
    """Webhook 签名无效、时间戳过期或重放攻击拦截。"""


class ReplayProtector:
    """线程安全的短窗口 Nonce 防重放缓存。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}

    def check_and_record(self, key: str, *, now_ts: float, window_sec: int) -> None:
        with self._lock:
            cutoff = now_ts - window_sec
            expired = [k for k, ts in self._seen.items() if ts < cutoff]
            for k in expired:
                self._seen.pop(k, None)
            if key in self._seen:
                raise ChannelAuthError("检测到重复的 Webhook 请求（防重放拦截）")
            self._seen[key] = now_ts


default_replay_protector = ReplayProtector()


def _parse_timestamp(raw_ts: str, *, now_ts: float, window_sec: int) -> str:
    cleaned = str(raw_ts or "").strip()
    if not cleaned:
        raise ChannelAuthError("缺少请求时间戳")
    try:
        val = float(cleaned)
    except ValueError as exc:
        raise ChannelAuthError("请求时间戳格式无效") from exc
    # 兼容毫秒级时间戳（如钉钉）
    sec_val = val / 1000.0 if val > 1e12 else val
    if abs(now_ts - sec_val) > window_sec:
        raise ChannelAuthError("请求时间戳超出允许防重放窗口")
    return cleaned


def _lower_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items()}


def verify_channel_signature(
    *,
    platform: str,
    channel_id: str,
    headers: Mapping[str, str],
    raw_body: bytes,
    secrets: Mapping[str, str],
    window_sec: int = 300,
    now_ts: float | None = None,
    replay_protector: ReplayProtector | None = None,
) -> None:
    """按平台规范校验 Webhook 签名、时间戳窗口与 Nonce 防重放。"""
    hdrs = _lower_headers(headers)
    cur_ts = time.time() if now_ts is None else now_ts
    protector = replay_protector or default_replay_protector
    plat = platform.strip().lower()

    if plat == "feishu":
        ts = _parse_timestamp(
            hdrs.get("x-lark-request-timestamp", ""), now_ts=cur_ts, window_sec=window_sec
        )
        nonce = hdrs.get("x-lark-request-nonce", "").strip()
        sig = hdrs.get("x-lark-signature", "").strip()
        encrypt_key = str(secrets.get("encrypt_key") or secrets.get("signing_secret") or "").strip()
        if not (nonce and sig and encrypt_key):
            raise ChannelAuthError("飞书 Webhook 缺少签名或密钥")
        expected = hashlib.sha256(
            f"{ts}{nonce}{encrypt_key}".encode() + raw_body
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise ChannelAuthError("飞书 Webhook 签名校验失败")
        protector.check_and_record(
            f"feishu:{channel_id}:{ts}:{nonce}", now_ts=cur_ts, window_sec=window_sec
        )
        return

    if plat == "dingtalk":
        ts = _parse_timestamp(
            hdrs.get("timestamp") or hdrs.get("x-dingtalk-timestamp", ""),
            now_ts=cur_ts,
            window_sec=window_sec,
        )
        sig = (hdrs.get("sign") or hdrs.get("x-dingtalk-sign") or "").strip()
        app_secret = str(secrets.get("app_secret") or secrets.get("signing_secret") or "").strip()
        if not (sig and app_secret):
            raise ChannelAuthError("钉钉 Webhook 缺少签名或密钥")
        string_to_sign = f"{ts}\n{app_secret}".encode()
        digest = hmac.new(app_secret.encode("utf-8"), string_to_sign, hashlib.sha256).digest()
        expected = base64.b64encode(digest).decode("ascii")
        if not hmac.compare_digest(expected, sig):
            raise ChannelAuthError("钉钉 Webhook 签名校验失败")
        protector.check_and_record(
            f"dingtalk:{channel_id}:{ts}:{sig[:16]}", now_ts=cur_ts, window_sec=window_sec
        )
        return

    if plat == "wecom":
        ts = _parse_timestamp(
            hdrs.get("x-wecom-timestamp") or hdrs.get("timestamp", ""),
            now_ts=cur_ts,
            window_sec=window_sec,
        )
        nonce = (hdrs.get("x-wecom-nonce") or hdrs.get("nonce") or "").strip()
        sig = (hdrs.get("x-wecom-signature") or hdrs.get("signature") or "").strip()
        token = str(secrets.get("token") or secrets.get("signing_secret") or "").strip()
        if not (nonce and sig and token):
            raise ChannelAuthError("企业微信 Webhook 缺少签名或密钥")
        expected = hmac.new(
            token.encode("utf-8"),
            f"{ts}:{nonce}:".encode() + raw_body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise ChannelAuthError("企业微信 Webhook 签名校验失败")
        protector.check_and_record(
            f"wecom:{channel_id}:{ts}:{nonce}", now_ts=cur_ts, window_sec=window_sec
        )
        return

    raise ChannelAuthError(f"不支持的 IM 平台: {platform}")
