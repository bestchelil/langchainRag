"""LLMProvider 端口适配器：封装 LangChain 真流式模型与测试用可调用替身。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from backend.app.core.observability import LLM_CALL_DURATION, LLM_CALLS_TOTAL
from backend.app.core.ports import ToolAwareResponse, ToolCallRequest, ToolDefinition

_THINK_TAG_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)


def _to_langchain_messages(messages: Sequence[Mapping[str, Any]]) -> list[BaseMessage]:
    """将标准消息字典列表转换为 LangChain 消息对象（支持 tool_calls 与 ToolMessage）。"""
    lc_msgs: list[BaseMessage] = []
    for m in messages:
        role = str(m.get("role", "user")).strip()
        raw_content = m.get("content", "")
        content = "" if raw_content is None else str(raw_content)
        if role == "system":
            lc_msgs.append(SystemMessage(content=content))
        elif role == "assistant":
            raw_tcs = m.get("tool_calls")
            if isinstance(raw_tcs, Sequence) and not isinstance(raw_tcs, (str, bytes)) and raw_tcs:
                normalized_tcs: list[dict[str, Any]] = []
                for idx, tc in enumerate(raw_tcs):
                    if not isinstance(tc, Mapping):
                        continue
                    tc_args = tc.get("args")
                    normalized_tcs.append(
                        {
                            "id": str(tc.get("id") or f"call_{idx}"),
                            "name": str(tc.get("name") or ""),
                            "args": dict(tc_args) if isinstance(tc_args, Mapping) else {},
                            "type": "tool_call",
                        }
                    )
                lc_msgs.append(AIMessage(content=content, tool_calls=normalized_tcs))
            else:
                lc_msgs.append(AIMessage(content=content))
        elif role == "tool":
            tool_name = str(m.get("name") or "").strip() or None
            lc_msgs.append(
                ToolMessage(
                    content=content,
                    tool_call_id=str(m.get("tool_call_id") or ""),
                    name=tool_name,
                )
            )
        else:
            lc_msgs.append(HumanMessage(content=content))
    return lc_msgs


def _split_think_tags(text: str) -> tuple[str, str]:
    """仅用于展示层面剥离推理模型 <think>...</think> 标签，绝不用于工具解析。"""
    if "<think>" not in text:
        return "", text
    thoughts: list[str] = []

    def _collect(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if inner:
            thoughts.append(inner)
        return ""

    clean = _THINK_TAG_RE.sub(_collect, text).strip()
    return "\n".join(thoughts), clean


def _extract_reasoning_content(resp: Any) -> str:
    """从 AIMessage additional_kwargs 或内容块提取原生推理文本。"""
    parts: list[str] = []
    extra = getattr(resp, "additional_kwargs", None)
    if isinstance(extra, Mapping):
        rc = extra.get("reasoning_content")
        if isinstance(rc, str) and rc.strip():
            parts.append(rc.strip())
    raw_content = getattr(resp, "content", None)
    if isinstance(raw_content, list):
        for item in raw_content:
            if not isinstance(item, Mapping):
                continue
            btype = str(item.get("type") or "").strip().lower()
            if btype in {"reasoning", "thinking"}:
                text = item.get("reasoning") or item.get("thinking") or item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
    return "\n".join(parts)


def _extract_tool_calls(resp: Any) -> tuple[list[ToolCallRequest], list[dict[str, Any]]]:
    """提取模型原生返回的 tool_calls 与格式异常的 invalid_tool_calls。"""
    valid: list[ToolCallRequest] = []
    invalid: list[dict[str, Any]] = []

    raw_calls = getattr(resp, "tool_calls", None) or []
    for idx, item in enumerate(raw_calls):
        if isinstance(item, Mapping):
            name = str(item.get("name") or "").strip()
            call_id = str(item.get("id") or f"call_{idx}")
            raw_args = item.get("args")
        else:
            name = str(getattr(item, "name", "") or "").strip()
            call_id = str(getattr(item, "id", None) or f"call_{idx}")
            raw_args = getattr(item, "args", None)

        if not name:
            invalid.append({"id": call_id, "name": name, "error": "missing tool name"})
            continue

        if raw_args is None:
            parsed_args: dict[str, Any] = {}
        elif isinstance(raw_args, Mapping):
            parsed_args = dict(raw_args)
        elif isinstance(raw_args, str):
            try:
                loaded = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                invalid.append({"id": call_id, "name": name, "args": raw_args, "error": str(exc)})
                continue
            if not isinstance(loaded, dict):
                invalid.append({"id": call_id, "name": name, "args": raw_args, "error": "not dict"})
                continue
            parsed_args = loaded
        else:
            invalid.append({"id": call_id, "name": name, "error": "unsupported args type"})
            continue

        valid.append(ToolCallRequest(id=call_id, name=name, args=parsed_args))

    raw_invalid = getattr(resp, "invalid_tool_calls", None) or []
    for bad in raw_invalid:
        if isinstance(bad, Mapping):
            invalid.append(dict(bad))
        else:
            invalid.append({"raw": str(bad)})

    return valid, invalid


def _to_openai_tool_schemas(tools: Sequence[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters_schema,
            },
        }
        for t in tools
    ]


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


def _resolve_model_name(model: Any) -> str:
    raw = (
        getattr(model, "model_name", None)
        or getattr(model, "model", None)
        or type(model).__name__
    )
    return str(raw).strip()[:120] or "unknown"


class LangChainLLMProvider:
    """基于 LangChain BaseChatModel 的真流式与同步生成适配器。"""

    def __init__(self, model: BaseChatModel) -> None:
        self.model = model
        self._model_name = _resolve_model_name(model)

    def generate(self, messages: Sequence[Mapping[str, Any]]) -> str:
        start = time.perf_counter()
        status = "ok"
        try:
            resp = self.model.invoke(_to_langchain_messages(messages))
            return _extract_chunk_text(resp)
        except Exception:
            status = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            LLM_CALLS_TOTAL.labels(model=self._model_name, status=status).inc()
            LLM_CALL_DURATION.labels(model=self._model_name).observe(duration)

    def stream(self, messages: Sequence[Mapping[str, Any]]) -> Iterator[str]:
        lc_msgs = _to_langchain_messages(messages)
        start = time.perf_counter()
        status = "ok"
        try:
            for chunk in self.model.stream(lc_msgs):
                delta = _extract_chunk_text(chunk)
                if delta:
                    yield delta
        except GeneratorExit:
            status = "aborted"
            raise
        except Exception:
            status = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            LLM_CALLS_TOTAL.labels(model=self._model_name, status=status).inc()
            LLM_CALL_DURATION.labels(model=self._model_name).observe(duration)

    def invoke_with_tools(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str | None = None,
    ) -> ToolAwareResponse:
        lc_msgs = _to_langchain_messages(messages)
        if tools:
            schemas = _to_openai_tool_schemas(tools)
            if tool_choice is not None:
                runnable = self.model.bind_tools(schemas, tool_choice=tool_choice)
            else:
                runnable = self.model.bind_tools(schemas)
        else:
            runnable = self.model

        start = time.perf_counter()
        status = "ok"
        try:
            resp = runnable.invoke(lc_msgs)
        except Exception:
            status = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            LLM_CALLS_TOTAL.labels(model=self._model_name, status=status).inc()
            LLM_CALL_DURATION.labels(model=self._model_name).observe(duration)

        raw_text = _extract_chunk_text(resp)
        tag_thought, clean_text = _split_think_tags(raw_text)
        native_thought = _extract_reasoning_content(resp)
        reasoning = "\n".join(p for p in (native_thought, tag_thought) if p).strip()
        tool_calls, invalid_calls = _extract_tool_calls(resp)
        return ToolAwareResponse(
            content=clean_text,
            tool_calls=tool_calls,
            reasoning_content=reasoning,
            invalid_tool_calls=invalid_calls,
        )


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


class CallableToolCallingLLMProvider:
    """兼容回调函数的 ToolCallingLLMProvider 测试替身。"""

    def __init__(
        self,
        fn: Callable[[list[dict[str, Any]], Sequence[ToolDefinition]], ToolAwareResponse],
    ) -> None:
        self.fn = fn

    def invoke_with_tools(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str | None = None,
    ) -> ToolAwareResponse:
        _ = tool_choice
        normalized = [dict(m) for m in messages]
        return self.fn(normalized, list(tools))
