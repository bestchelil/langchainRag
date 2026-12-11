"""LLMProvider 端口适配器：封装 LangChain 真流式模型与测试用可调用替身。"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage


def _to_langchain_messages(messages: Sequence[Mapping[str, str]]) -> list[BaseMessage]:
    """将标准 role/content 字典列表转换为 LangChain 消息对象。"""
    lc_msgs: list[BaseMessage] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            lc_msgs.append(SystemMessage(content=content))
        elif role == "assistant":
            lc_msgs.append(AIMessage(content=content))
        else:
            lc_msgs.append(HumanMessage(content=content))
    return lc_msgs


def _extract_chunk_text(chunk: Any) -> str:
    """兼容不同 LangChain ChatModel 流式 chunk 的文本提取。"""
    content = getattr(chunk, "content", chunk)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content) if content else ""


class LangChainLLMProvider:
    """基于 LangChain BaseChatModel 的真流式与同步生成适配器。"""

    def __init__(self, model: BaseChatModel) -> None:
        self.model = model

    def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
        resp = self.model.invoke(_to_langchain_messages(messages))
        return _extract_chunk_text(resp)

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
        lc_msgs = _to_langchain_messages(messages)
        for chunk in self.model.stream(lc_msgs):
            delta = _extract_chunk_text(chunk)
            if delta:
                yield delta


class CallableLLMProvider:
    """兼容简单回调函数的适配器（用于测试覆盖 get_chat_model_fn 场景）。"""

    def __init__(
        self,
        fn: Callable[[list[dict[str, str]]], str],
        *,
        chunk_size: int = 32,
    ) -> None:
        self.fn = fn
        self.chunk_size = max(1, chunk_size)

    def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
        normalized = [{"role": m["role"], "content": m["content"]} for m in messages]
        return str(self.fn(normalized))

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
        answer = self.generate(messages)
        for idx in range(0, len(answer), self.chunk_size):
            part = answer[idx : idx + self.chunk_size]
            if part:
                yield part
