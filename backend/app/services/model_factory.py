"""模型工厂：按配置初始化聊天模型，并提供统一的消息调用入口。"""

from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from backend.app.config import Settings, get_settings
from backend.app.services.llm_pool import (
    LLMEndpoint,
    PooledChatModel,
    normalize_openai_base_url,
    parse_endpoint_configs,
)


def create_model(
    temperature: float | None = None,
    settings: Settings | None = None,
    user_agent: str | None = None,
    max_tokens: int | None = None,
    extra_body: dict[str, Any] | None = None,
    timeout: float = 120.0,
    max_retries: int = 3,
) -> BaseChatModel:
    """按配置初始化聊天模型（OpenAI 协议，指向 DeepSeek 端点）。

    temperature 传入时覆盖配置默认值，便于同一模型在不同采样场景复用。
    user_agent 传入时覆盖配置的 deepseek_user_agent，用于需要特定 UA 的聚合网关。
    max_tokens 传入时覆盖默认（None=不限制），用于推理模型限长，避免长推理链拖慢批量任务。
    extra_body 可传入提供商扩展参数（如关闭推理思考模式）。
    """
    settings = settings or get_settings()
    ua = settings.deepseek_user_agent if user_agent is None else user_agent
    extra: dict[str, Any] = {}
    if ua:
        extra["default_headers"] = {"User-Agent": ua}
    if max_tokens is not None:
        extra["max_tokens"] = max_tokens
    if extra_body:
        extra["extra_body"] = dict(extra_body)
    # 为批量图谱抽取/问答设置超时与重试，减少上游连接抖动导致的 OpenAIConnectionError
    extra.setdefault("timeout", float(timeout))
    extra.setdefault("max_retries", int(max_retries))
    return init_chat_model(
        model_provider="openai",
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        temperature=settings.deepseek_temperature if temperature is None else temperature,
        **extra,
    )


def _resolve_task_model_settings(
    settings: Settings,
    *,
    prefix: str,
) -> tuple[Settings, str, bool]:
    """解析任务级独立模型配置（如 graph_extraction_* / wiki_*），空值回退 deepseek_*。"""
    base_url = str(getattr(settings, f"{prefix}_base_url", "") or "").strip()
    api_key = str(getattr(settings, f"{prefix}_api_key", "") or "").strip()
    model_name = str(getattr(settings, f"{prefix}_model", "") or "").strip()
    ua = str(getattr(settings, f"{prefix}_user_agent", "") or "").strip()

    resolved_base = normalize_openai_base_url(base_url or settings.deepseek_base_url)
    resolved_key = api_key or settings.deepseek_api_key
    resolved_model = model_name or settings.deepseek_model
    resolved_ua = ua or settings.deepseek_user_agent

    scoped = settings.model_copy(
        update={
            "deepseek_base_url": resolved_base,
            "deepseek_api_key": resolved_key,
            "deepseek_model": resolved_model,
            "deepseek_user_agent": resolved_ua,
        }
    )
    return scoped, resolved_ua, bool(resolved_key.strip())


def resolve_task_endpoints(
    settings: Settings,
    *,
    prefix: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> list[LLMEndpoint]:
    """解析图谱/Wiki 任务的端点列表（优先 *_endpoints，否则回退单组配置或 deepseek_*）。"""
    scoped, ua, _ = _resolve_task_model_settings(settings, prefix=prefix)
    raw_extra = getattr(settings, f"{prefix}_extra_body", None) or {}
    default_extra = dict(raw_extra) if isinstance(raw_extra, dict) and raw_extra else None
    default_temp = (
        float(getattr(settings, f"{prefix}_temperature", 0.3))
        if temperature is None
        else float(temperature)
    )
    default_tokens = (
        int(getattr(settings, f"{prefix}_max_tokens", 8192))
        if max_tokens is None
        else int(max_tokens)
    )
    default_timeout = float(getattr(settings, f"{prefix}_timeout_sec", 60.0))
    default_retries = int(getattr(settings, f"{prefix}_max_retries", 1))
    raw_eps = getattr(settings, f"{prefix}_endpoints", None) or []
    return parse_endpoint_configs(
        raw_eps,
        default_base_url=scoped.deepseek_base_url,
        default_api_key=scoped.deepseek_api_key,
        default_model=scoped.deepseek_model,
        default_user_agent=ua,
        default_extra_body=default_extra,
        default_temperature=default_temp,
        default_max_tokens=default_tokens,
        default_timeout_sec=default_timeout,
        default_max_retries=default_retries,
    )


def build_task_chat_model(
    settings: Settings,
    *,
    prefix: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
    create_model_fn: Any = None,
) -> Any:
    """构建图谱或 Wiki 聊天模型：多端点自动启用 PooledChatModel，单端点直走 create_model。"""
    factory = create_model_fn or create_model
    endpoints = resolve_task_endpoints(
        settings,
        prefix=prefix,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    if len(endpoints) >= 2:
        cooldown = float(getattr(settings, f"{prefix}_cooldown_sec", 20.0))
        return PooledChatModel(
            endpoints,
            base_settings=settings,
            create_model_fn=factory,
            cooldown_sec=cooldown,
        )
    if len(endpoints) == 1:
        ep = endpoints[0]
        scoped = settings.model_copy(
            update={
                "deepseek_base_url": ep.base_url,
                "deepseek_api_key": ep.api_key,
                "deepseek_model": ep.model,
                "deepseek_user_agent": ep.user_agent,
            }
        )
        return factory(
            temperature=ep.temperature,
            settings=scoped,
            user_agent=ep.user_agent,
            max_tokens=ep.max_tokens,
            extra_body=ep.extra_body,
            timeout=ep.timeout_sec,
            max_retries=ep.max_retries,
        )
    kwargs = (
        resolve_graph_model_kwargs(settings, temperature=temperature, max_tokens=max_tokens)
        if prefix == "graph_extraction"
        else resolve_wiki_model_kwargs(settings, temperature=temperature, max_tokens=max_tokens)
    )
    return factory(**kwargs)


def has_graph_llm_configured(settings: Settings) -> bool:
    """判断图谱抽取模型 API Key 是否已配置（含 *_endpoints 与回退 deepseek_api_key）。"""
    return bool(resolve_task_endpoints(settings, prefix="graph_extraction"))


def has_wiki_llm_configured(settings: Settings) -> bool:
    """判断 Auto-Wiki 模型 API Key 是否已配置（含 *_endpoints 与回退 deepseek_api_key）。"""
    return bool(resolve_task_endpoints(settings, prefix="wiki"))


def resolve_graph_model_kwargs(
    settings: Settings,
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """构造图谱抽取专用 create_model(**kwargs) 参数，优先使用 graph_extraction_*。"""
    scoped, ua, _ = _resolve_task_model_settings(settings, prefix="graph_extraction")
    raw_extra = getattr(settings, "graph_extraction_extra_body", None) or {}
    return {
        "temperature": (
            float(getattr(settings, "graph_extraction_temperature", 0.3))
            if temperature is None
            else temperature
        ),
        "max_tokens": (
            int(getattr(settings, "graph_extraction_max_tokens", 8192))
            if max_tokens is None
            else max_tokens
        ),
        "settings": scoped,
        "user_agent": ua,
        "extra_body": dict(raw_extra) if isinstance(raw_extra, dict) and raw_extra else None,
    }


def resolve_wiki_model_kwargs(
    settings: Settings,
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """构造 Auto-Wiki 专用 create_model(**kwargs) 参数，优先使用 wiki_*。"""
    scoped, ua, _ = _resolve_task_model_settings(settings, prefix="wiki")
    raw_extra = getattr(settings, "wiki_extra_body", None) or {}
    return {
        "temperature": (
            float(getattr(settings, "wiki_temperature", 0.2))
            if temperature is None
            else temperature
        ),
        "max_tokens": (
            int(getattr(settings, "wiki_max_tokens", 4000))
            if max_tokens is None
            else max_tokens
        ),
        "settings": scoped,
        "user_agent": ua,
        "extra_body": dict(raw_extra) if isinstance(raw_extra, dict) and raw_extra else None,
    }


async def invoke_text(
    model: BaseChatModel,
    prompt: str,
) -> tuple[str, dict[str, Any]]:
    """调用模型生成文本，返回 (文本, usage 元数据)。"""
    response = await model.ainvoke([prompt])
    if not isinstance(response, AIMessage):
        raise TypeError(f"聊天模型不支持的消息类型: {type(response).__name__}")

    return response.text, dict(response.usage_metadata or {})
