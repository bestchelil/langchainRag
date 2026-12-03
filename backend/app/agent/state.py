"""Agent state, tool specifications, and SSE event structures."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class AgentEvent:
    event: str  # thinking | tool_call | tool_result | citation | token | done
    data: dict[str, Any]


@dataclass
class AgentResult:
    answer: str
    thinking_trace: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    steps: int = 0
