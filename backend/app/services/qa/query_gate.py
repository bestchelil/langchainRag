"""分层澄清门控（RAC ask-or-answer，适配多知识库 source_id 契约）。

决策顺序（零成本信号优先，中间地带才调用轻量模型）：
1. empty：未命中任何候选块 → 交由问答层提示未找到；
2. dual_consensus：Top-1 子块在 Dense 与 BM25 两路均排第 1 → 直接回答；
3. dispersion：Top-K 候选块里最频繁来源文档（source_id）占比 < 阈值 → 触发澄清；
4. llm：同文档集中但非双路一致 → 调轻量 Gate 模型判定是否足够具体；任何异常均安全回退直接回答。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.config import Settings, get_settings
from backend.app.core.ports import LLMProvider
from backend.app.services import model_factory
from backend.app.services.qa.llm_adapter import LangChainLLMProvider

_GATE_PROMPT_TEMPLATE = (
    "你是检索系统的置信度判断器。下面给出用户问题与检索到的文档块。\n"
    "你的任务：判断这些检索块是否「具体、直接」地回答了用户问题（true），"
    "还是存在歧义、答非所问、或缺少问题所问的那个具体点，需要向用户澄清真实意图（false）。\n"
    "判定标准（务必严格）：\n"
    "- 主题相关不等于可答。若块只讲通用概念而缺少问题所问的具体对象/函数/参数/指标，判 false。\n"
    "- 只有块里确实包含了能直接回答该问题的具体内容时，才判 true。\n"
    '只输出 JSON：{"confident": 布尔值, "reason": "一句话"}\n'
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}\n{blocks}"
)

_CLARIFY_PROMPT_TEMPLATE = (
    "你是{assistant_role}。用户的问题在检索结果中存在歧义，需要向用户澄清其真实意图。\n"
    "基于下面的检索块，生成 2-4 个候选「意图方向/子问题」，每个方向必须 grounded 在检索块上"
    "（即检索块里确实存在对应内容），用中文短语表达，并尽量带上关键英文标识符或专有名词。\n"
    "直接输出一个 JSON 字符串数组，每个元素是一个候选方向（字符串）。"
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}\n{blocks}"
)

_MAX_BLOCK_CHARS = 400
_MAX_CONTEXT_CHARS = 2400


@dataclass(frozen=True)
class GateDecision:
    """一次澄清门控判断产物。"""

    action: str  # 动作："answer"（直接回答）| "clarify"（追问澄清）
    confident: bool
    reason: str
    source: str  # 判定来源：empty | dual_consensus | dispersion | llm | llm_fallback
    options: tuple[str, ...] = ()


def _blocks_context(
    sources: Sequence[Mapping[str, Any]], *, max_chars: int = _MAX_CONTEXT_CHARS
) -> str:
    lines: list[str] = []
    used = 0
    for i, s in enumerate(sources[:10], 1):
        content = str(s.get("content") or "").strip()
        if not content:
            continue
        line = f"[块{i}] {content[:_MAX_BLOCK_CHARS]}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def _dual_consensus(sources: Sequence[Mapping[str, Any]]) -> bool:
    """Top-1 子块在语义（dense）与字面（sparse）两路都排第 1。"""
    if not sources:
        return False
    top = sources[0]
    return top.get("dense_rank") == 1 and top.get("sparse_rank") == 1


def _source_concentration(sources: Sequence[Mapping[str, Any]], k: int) -> float:
    """Top-K 子块中最频繁来源文档（source_id）占比。"""
    docs = [s.get("source_id") for s in sources[:k] if s.get("source_id")]
    if not docs:
        return 1.0
    return Counter(docs).most_common(1)[0][1] / len(docs)


def _strip_code_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned


def _parse_confident(content: str) -> dict[str, Any] | None:
    cleaned = _strip_code_fence(content)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or "confident" not in parsed:
        return None
    return {"confident": bool(parsed["confident"]), "reason": str(parsed.get("reason", ""))}


def _parse_json_array(content: str) -> list[str]:
    cleaned = _strip_code_fence(content)
    start, end = cleaned.find("["), cleaned.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x).strip() for x in parsed if str(x).strip()]


def _build_gate_llm(settings: Settings) -> LLMProvider:
    base_url = settings.gate_base_url or settings.deepseek_base_url
    api_key = settings.gate_api_key or settings.deepseek_api_key
    model_name = settings.gate_model or settings.deepseek_model
    ua = settings.gate_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(
        update={
            "deepseek_base_url": base_url,
            "deepseek_api_key": api_key,
            "deepseek_model": model_name,
            "deepseek_user_agent": ua,
        }
    )
    model = model_factory.create_model(
        temperature=settings.gate_temperature,
        settings=s,
        user_agent=ua,
        max_tokens=settings.gate_max_tokens,
    )
    return LangChainLLMProvider(model)


def _build_clarify_llm(settings: Settings) -> LLMProvider:
    base_url = settings.clarify_base_url or settings.deepseek_base_url
    api_key = settings.clarify_api_key or settings.deepseek_api_key
    model_name = settings.clarify_model or settings.deepseek_model
    ua = settings.clarify_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(
        update={
            "deepseek_base_url": base_url,
            "deepseek_api_key": api_key,
            "deepseek_model": model_name,
            "deepseek_user_agent": ua,
        }
    )
    model = model_factory.create_model(
        temperature=settings.clarify_temperature,
        settings=s,
        user_agent=ua,
        max_tokens=settings.clarify_max_tokens,
    )
    return LangChainLLMProvider(model)


def evaluate_gate(
    sources: Sequence[Mapping[str, Any]],
    *,
    query_text: str,
    settings: Settings | None = None,
    llm_provider: LLMProvider | None = None,
) -> GateDecision:
    """分层澄清门控：先查确定性低成本信号，中间地带调用 Gate 模型判定。"""
    settings = settings or get_settings()
    if not sources:
        return GateDecision("clarify", False, "检索未命中任何子块", "empty")

    if _dual_consensus(sources):
        return GateDecision(
            "answer", True, "Top-1 子块在语义与字面两路均排第一", "dual_consensus"
        )

    k = min(len(sources), settings.gate_top_k)
    conc = _source_concentration(sources, k)
    if conc < settings.gate_doc_concentration_threshold:
        return GateDecision(
            "clarify",
            False,
            f"Top-{k} 命中分散在多个文档（集中度 {conc:.2f}）",
            "dispersion",
        )

    try:
        llm = llm_provider or _build_gate_llm(settings)
        prompt = _GATE_PROMPT_TEMPLATE.replace("{question}", query_text).replace(
            "{blocks}", _blocks_context(sources)
        )
        raw = llm.generate([{"role": "user", "content": prompt}])
        parsed = _parse_confident(raw)
    except Exception:
        return GateDecision("answer", True, "门控模型调用失败，回退直接回答", "llm_fallback")

    if parsed is None:
        return GateDecision("answer", True, "门控输出无法解析，回退直接回答", "llm_fallback")

    if parsed["confident"]:
        return GateDecision("answer", True, parsed["reason"], "llm")
    return GateDecision("clarify", False, parsed["reason"], "llm")


def generate_clarifications(
    query_text: str,
    sources: Sequence[Mapping[str, Any]],
    *,
    settings: Settings | None = None,
    llm_provider: LLMProvider | None = None,
    retries: int = 1,
) -> list[str]:
    """基于检索候选生成 2-4 个 grounded 追问方向，失败返回空列表。"""
    if not sources:
        return []
    settings = settings or get_settings()
    try:
        llm = llm_provider or _build_clarify_llm(settings)
        assistant_role = (
            str(getattr(settings, "qa_assistant_role", "知识库问答助手") or "").strip()
            or "知识库问答助手"
        )
        prompt = (
            _CLARIFY_PROMPT_TEMPLATE.replace("{assistant_role}", assistant_role)
            .replace("{question}", query_text)
            .replace("{blocks}", _blocks_context(sources))
        )
    except Exception:
        return []

    for _ in range(retries + 1):
        try:
            raw = llm.generate([{"role": "user", "content": prompt}])
        except Exception:
            continue
        options = _parse_json_array(raw)
        if options:
            return options[:4]
    return []
