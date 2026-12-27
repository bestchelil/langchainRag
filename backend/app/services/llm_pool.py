"""同模型多账号 LLM 端点池：支持 base_url + api_key 列表、最少在途调度、冷却熔断与故障转移。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)


def normalize_openai_base_url(base_url: str) -> str:
    """规范化 OpenAI 兼容 base_url：裸域名自动补 /v1，已有路径原样保留。"""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    if parts.scheme and parts.netloc and parts.path.strip("/") == "":
        return cleaned + "/v1"
    return cleaned


@dataclass(frozen=True)
class LLMEndpoint:
    """单个 OpenAI 兼容账号端点配置（日志中仅输出 name/host，严禁打印 api_key）。"""

    name: str
    base_url: str
    api_key: str
    model: str
    user_agent: str = ""
    extra_body: dict[str, Any] | None = None
    temperature: float = 0.3
    max_tokens: int = 8192
    timeout_sec: float = 60.0
    max_retries: int = 1


def _safe_endpoint_label(idx: int, base_url: str) -> str:
    host = urlsplit(base_url).netloc or "default"
    return f"ep-{idx + 1}({host})"


def _is_transient_error(exc: Exception) -> bool:
    """判定是否属于可跨账号故障转移的瞬时上游错误（429/5xx/超时/连接/SSL）。"""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500 or status == 408):
        return True
    name = type(exc).__name__.lower()
    if any(
        tok in name
        for tok in (
            "ratelimit",
            "timeout",
            "connection",
            "internalserver",
            "serviceunavailable",
            "apiconnection",
            "apistatus",
            "badgateway",
            "gateway",
        )
    ):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "429",
            "rate limit",
            "too many requests",
            "timeout",
            "timed out",
            "connection reset",
            "connection refused",
            "ssl",
            "502",
            "503",
            "504",
            "overloaded",
            "temporarily unavailable",
        )
    )


def _cooldown_for_error(exc: Exception, base_cooldown_sec: float) -> float:
    base = max(0.0, float(base_cooldown_sec))
    if base <= 0:
        return 0.0
    status = getattr(exc, "status_code", None)
    msg = str(exc).lower()
    if status == 429 or "429" in msg or "rate limit" in msg or "too many requests" in msg:
        return max(base, 30.0)
    return base


def parse_endpoint_configs(
    raw_endpoints: Sequence[Mapping[str, Any]] | None,
    *,
    default_base_url: str,
    default_api_key: str,
    default_model: str,
    default_user_agent: str = "",
    default_extra_body: dict[str, Any] | None = None,
    default_temperature: float = 0.3,
    default_max_tokens: int = 8192,
    default_timeout_sec: float = 60.0,
    default_max_retries: int = 1,
) -> list[LLMEndpoint]:
    """解析多账号端点列表；最小只需 base_url + api_key，其余参数继承任务级默认值。"""
    endpoints: list[LLMEndpoint] = []
    if raw_endpoints:
        for item in raw_endpoints:
            if not isinstance(item, Mapping):
                continue
            api_key = str(item.get("api_key") or "").strip()
            raw_base = str(item.get("base_url") or default_base_url or "").strip()
            base_url = normalize_openai_base_url(raw_base)
            if not api_key or not base_url:
                continue
            model = str(item.get("model") or default_model or "").strip()
            ua = str(item.get("user_agent") or default_user_agent or "").strip()
            raw_extra = item.get("extra_body")
            if isinstance(raw_extra, Mapping):
                extra_body: dict[str, Any] | None = dict(raw_extra)
            elif isinstance(default_extra_body, Mapping) and default_extra_body:
                extra_body = dict(default_extra_body)
            else:
                extra_body = None
            endpoints.append(
                LLMEndpoint(
                    name=_safe_endpoint_label(len(endpoints), base_url),
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    user_agent=ua,
                    extra_body=extra_body,
                    temperature=float(item.get("temperature", default_temperature)),
                    max_tokens=int(item.get("max_tokens", default_max_tokens)),
                    timeout_sec=float(item.get("timeout_sec", default_timeout_sec)),
                    max_retries=int(item.get("max_retries", default_max_retries)),
                )
            )
        if endpoints:
            return endpoints

    norm_default = normalize_openai_base_url(default_base_url)
    clean_key = (default_api_key or "").strip()
    if clean_key and norm_default:
        return [
            LLMEndpoint(
                name=_safe_endpoint_label(0, norm_default),
                base_url=norm_default,
                api_key=clean_key,
                model=(default_model or "").strip(),
                user_agent=(default_user_agent or "").strip(),
                extra_body=dict(default_extra_body) if default_extra_body else None,
                temperature=float(default_temperature),
                max_tokens=int(default_max_tokens),
                timeout_sec=float(default_timeout_sec),
                max_retries=int(default_max_retries),
            )
        ]
    return []


class PooledChatModel:
    """线程安全的同模型多账号调用池（兼容 LangChain model.invoke/stream 接口）。"""

    def __init__(
        self,
        endpoints: Sequence[LLMEndpoint],
        *,
        base_settings: Any,
        create_model_fn: Callable[..., Any],
        cooldown_sec: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not endpoints:
            raise ValueError("PooledChatModel requires at least one LLMEndpoint")
        self._endpoints = list(endpoints)
        self._base_settings = base_settings
        self._create_model_fn = create_model_fn
        self._cooldown_sec = max(0.0, float(cooldown_sec))
        self._clock = clock
        self._lock = threading.Lock()
        self._models: dict[int, Any] = {}
        self._in_flight: list[int] = [0] * len(self._endpoints)
        self._cooldown_until: list[float] = [0.0] * len(self._endpoints)
        self._consecutive_failures: list[int] = [0] * len(self._endpoints)
        self._rr_cursor = 0
        # 暴露 model_name 供 LangChainLLMProvider 指标标签读取
        self.model_name = self._endpoints[0].model

    def _get_model(self, idx: int) -> Any:
        with self._lock:
            cached = self._models.get(idx)
            if cached is not None:
                return cached
        ep = self._endpoints[idx]
        scoped = self._base_settings.model_copy(
            update={
                "deepseek_base_url": ep.base_url,
                "deepseek_api_key": ep.api_key,
                "deepseek_model": ep.model,
                "deepseek_user_agent": ep.user_agent,
            }
        )
        built = self._create_model_fn(
            temperature=ep.temperature,
            settings=scoped,
            user_agent=ep.user_agent,
            max_tokens=ep.max_tokens,
            extra_body=ep.extra_body,
            timeout=ep.timeout_sec,
            max_retries=ep.max_retries,
        )
        with self._lock:
            existing = self._models.get(idx)
            if existing is not None:
                return existing
            self._models[idx] = built
            return built

    def _pick_order(self) -> list[int]:
        now = self._clock()
        with self._lock:
            n = len(self._endpoints)
            start = self._rr_cursor % n
            self._rr_cursor = (self._rr_cursor + 1) % n
            healthy = [
                i for i in range(n) if self._cooldown_until[i] <= now
            ]
            cooling = [
                i for i in range(n) if self._cooldown_until[i] > now
            ]
            healthy.sort(key=lambda i: (self._in_flight[i], (i - start) % n))
            cooling.sort(key=lambda i: (self._cooldown_until[i], self._in_flight[i]))
            return healthy + cooling

    def invoke(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        order = self._pick_order()
        last_exc: Exception | None = None
        for attempt, idx in enumerate(order):
            ep = self._endpoints[idx]
            with self._lock:
                self._in_flight[idx] += 1
            try:
                model = self._get_model(idx)
                resp = model.invoke(messages, *args, **kwargs)
                with self._lock:
                    self._cooldown_until[idx] = 0.0
                    self._consecutive_failures[idx] = 0
                return resp
            except Exception as exc:
                last_exc = exc
                if not _is_transient_error(exc) or attempt >= len(order) - 1:
                    raise
                base_cd = _cooldown_for_error(exc, self._cooldown_sec)
                with self._lock:
                    self._consecutive_failures[idx] += 1
                    fail_streak = self._consecutive_failures[idx]
                    cd = (
                        min(300.0, base_cd * (2 ** min(fail_streak - 1, 5)))
                        if base_cd > 0
                        else 0.0
                    )
                    self._cooldown_until[idx] = self._clock() + cd
                logger.warning(
                    "LLM 端点 %s 调用失败（%s，连续失败=%d），冷却 %.0fs 并切换备用端点",
                    ep.name,
                    type(exc).__name__,
                    fail_streak,
                    cd,
                )
            finally:
                with self._lock:
                    self._in_flight[idx] = max(0, self._in_flight[idx] - 1)
        assert last_exc is not None
        raise last_exc

    def stream(self, messages: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        idx = self._pick_order()[0]
        model = self._get_model(idx)
        yield from model.stream(messages, *args, **kwargs)
