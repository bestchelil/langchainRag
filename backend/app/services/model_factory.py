"""模型工厂：按配置初始化聊天模型，并提供统一的消息调用入口。"""

from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from backend.app.config import Settings, get_settings


def create_model(
    temperature: float | None = None,
    settings: Settings | None = None,
    user_agent: str | None = None,
    max_tokens: int | None = None,
) -> BaseChatModel:
    """按配置初始化聊天模型（OpenAI 协议，指向 DeepSeek 端点）。

    temperature 传入时覆盖配置默认值，便于同一模型在不同采样场景复用。
    user_agent 传入时覆盖配置的 deepseek_user_agent，用于需要特定 UA 的聚合网关。
    max_tokens 传入时覆盖默认（None=不限制），用于推理模型限长，避免长推理链拖慢批量任务。
    """
    settings = settings or get_settings()
    ua = settings.deepseek_user_agent if user_agent is None else user_agent
    extra: dict[str, Any] = {}
    if ua:
        extra["default_headers"] = {"User-Agent": ua}
    if max_tokens is not None:
        extra["max_tokens"] = max_tokens
    return init_chat_model(
        model_provider="openai",
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        temperature=settings.deepseek_temperature if temperature is None else temperature,
        **extra,
    )


async def invoke_text(
    model: BaseChatModel,
    prompt: str,
) -> tuple[str, dict[str, Any]]:
    """调用模型生成文本，返回 (文本, usage 元数据)。"""
    response = await model.ainvoke([prompt])
    if not isinstance(response, AIMessage):
        raise TypeError(f"聊天模型不支持的消息类型: {type(response).__name__}")

    return response.text, dict(response.usage_metadata or {})
