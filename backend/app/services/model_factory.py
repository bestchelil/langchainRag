from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from backend.app.config import Settings, get_settings


def create_model(
    temperature: float | None = None,
    settings: Settings | None = None,
) -> BaseChatModel:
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
    response = await model.ainvoke([prompt])
    if not isinstance(response, AIMessage):
        raise TypeError(f"聊天模型不支持的消息类型: {type(response).__name__}")

    return response.text, dict(response.usage_metadata or {})
