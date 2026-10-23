"""模型工厂：按配置初始化聊天模型，并提供统一的消息调用入口。"""

from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from backend.app.config import Settings, get_settings


def create_model(
    temperature: float | None = None,
    settings: Settings | None = None,
) -> BaseChatModel:
    """按配置初始化聊天模型（OpenAI 协议，指向 DeepSeek 端点）。

    temperature 传入时覆盖配置默认值，便于同一模型在不同采样场景复用。
    """
    settings = settings or get_settings()
    return init_chat_model(
        model_provider="openai",
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        temperature=settings.deepseek_temperature if temperature is None else temperature,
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
