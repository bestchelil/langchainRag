"""ReAct autonomous reasoning loop with Thinking extraction and SSE event streaming."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from typing import Any

from backend.app.agent.state import AgentEvent, AgentResult, ToolSpec

_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)


def _split_thinking(text: str) -> tuple[str, str]:
    """Extract <think>...</think> blocks into (thinking, clean_text)."""
    thoughts: list[str] = []

    def _collect(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if inner:
            thoughts.append(inner)
        return ""

    clean = _THINK_RE.sub(_collect, text).strip()
    return "\n".join(thoughts), clean


def _parse_action(text: str) -> tuple[str, dict[str, Any]] | None:
    """Parse a JSON tool-call directive {"tool": "...", "args": {...}} if present."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or "tool" not in payload:
        return None
    tool_name = str(payload["tool"]).strip()
    args = payload.get("args") or {}
    if not tool_name or not isinstance(args, dict):
        return None
    return tool_name, args


def _build_system_prompt(tools: list[ToolSpec]) -> str:
    tool_desc = "\n".join(
        f"- {t.name}: {t.description} (args: {json.dumps(t.parameters, ensure_ascii=False)})"
        for t in tools
    )
    return (
        "你是一个基于知识库的 ReAct 推理助手。你可以先思考，再决定是否调用工具。\n"
        "如需调用工具，请仅输出 JSON：{\"tool\": \"工具名\", \"args\": {...}}。\n"
        "信息足够后，直接输出最终回答（不要输出工具 JSON），并注明依据。\n"
        f"可用工具：\n{tool_desc}"
    )


def stream_react_agent(
    question: str,
    *,
    tools: list[ToolSpec],
    model_fn: Callable[[list[dict[str, str]]], str],
    history: list[dict[str, str]] | None = None,
    max_steps: int = 8,
) -> Iterator[AgentEvent]:
    """Execute ReAct loop and yield structured SSE AgentEvents."""
    tool_map = {t.name: t for t in tools}
    messages: list[dict[str, str]] = [
        {"role": "system", "content": _build_system_prompt(tools)},
        *(history or []),
        {"role": "user", "content": question},
    ]

    thinking_parts: list[str] = []
    recorded_tools: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    seen_citation_ids: set[str] = set()
    final_answer = ""

    for step in range(1, max_steps + 1):
        raw_reply = model_fn(messages)
        thought, clean = _split_thinking(raw_reply)
        if thought:
            thinking_parts.append(thought)
            yield AgentEvent(event="thinking", data={"step": step, "delta": thought})

        action = _parse_action(clean) if step < max_steps else None
        if action is None:
            final_answer = clean
            for chunk in _chunk_tokens(final_answer):
                yield AgentEvent(event="token", data={"delta": chunk})
            break

        tool_name, tool_args = action
        yield AgentEvent(
            event="tool_call",
            data={"step": step, "tool": tool_name, "args": tool_args},
        )

        spec = tool_map.get(tool_name)
        if spec is None:
            tool_out: dict[str, Any] = {"error": f"unknown tool: {tool_name}"}
        else:
            try:
                tool_out = spec.fn(**tool_args)
            except Exception as exc:
                tool_out = {"error": f"{type(exc).__name__}: {exc}"}

        recorded_tools.append(
            {"step": step, "tool": tool_name, "args": tool_args, "output": tool_out}
        )
        yield AgentEvent(
            event="tool_result",
            data={"step": step, "tool": tool_name, "output": tool_out},
        )

        for cit in tool_out.get("citations", []) if isinstance(tool_out, dict) else []:
            cid = str(cit.get("chunk_id", ""))
            if cid and cid not in seen_citation_ids:
                seen_citation_ids.add(cid)
                citations.append(cit)
                yield AgentEvent(event="citation", data=cit)

        messages.append({"role": "assistant", "content": raw_reply})
        obs_payload = json.dumps(tool_out, ensure_ascii=False)
        messages.append(
            {
                "role": "user",
                "content": f"工具 {tool_name} 返回结果：\n{obs_payload}",
            }
        )

    yield AgentEvent(
        event="done",
        data={
            "answer": final_answer,
            "thinking_trace": "\n".join(thinking_parts),
            "tool_calls": recorded_tools,
            "citations": citations,
        },
    )


def _chunk_tokens(text: str, size: int = 32) -> list[str]:
    if not text:
        return []
    return [text[i : i + size] for i in range(0, len(text), size)]


def run_react_agent(
    question: str,
    *,
    tools: list[ToolSpec],
    model_fn: Callable[[list[dict[str, str]]], str],
    history: list[dict[str, str]] | None = None,
    max_steps: int = 8,
) -> AgentResult:
    """Run ReAct loop synchronously to completion and return AgentResult."""
    result = AgentResult(answer="", thinking_trace="")
    for ev in stream_react_agent(
        question,
        tools=tools,
        model_fn=model_fn,
        history=history,
        max_steps=max_steps,
    ):
        if ev.event == "done":
            result.answer = ev.data["answer"]
            result.thinking_trace = ev.data["thinking_trace"]
            result.tool_calls = ev.data["tool_calls"]
            result.citations = ev.data["citations"]
        elif ev.event in {"tool_call", "token"}:
            result.steps += 1
    return result
