"""澄清门控（RAC ask-or-answer，docs/25）。

检索后判断「直接答 or 向用户澄清」，避免对模糊 / 低确信的查询硬答。
分层门控：零成本确定性信号先筛，只有「中间地带」才调 LLM 兜底，把 LLM 调用次数压到最低。

- dual_consensus：top1 子块在 dense 与 sparse 两路都 rank1 → 直接答（最强确信信号）。
- dispersion：top-K 子块最频繁文档占比 < 阈值 → 澄清（跨文档歧义，离线验证 Q2/Q5）。
- 其余（中间地带）→ 轻量非推理模型（默认 minimax-m3.1-flash）判 confident。
  - confident=true → 直接答
  - confident=false → 澄清（上层再调 generate_clarifications 用强推理模型生成候选方向）

设计要点：
- 门控是「增强」，不是「前置条件」：任何 LLM 调用失败 / 解析失败一律回退「直接答」，
  绝不阻断检索主链路（与 query_expansion 同哲学）。
- 端点独立配置（gate_*/clarify_*），空值回退 deepseek_*，与问答主模型解耦。
"""
import asyncio
import concurrent.futures
import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from backend.app.config import Settings, get_settings
from backend.app.services import model_factory

_GATE_PROMPT_TEMPLATE = (
    "你是检索系统的置信度判断器。下面给出用户问题与检索到的文档块。\n"
    "你的任务：判断这些检索块是否「具体、直接」地回答了用户问题（true），"
    "还是存在歧义、答非所问、或缺少问题所问的那个具体点，需要向用户澄清真实意图（false）。\n"
    "判定标准（务必严格）：\n"
    "- 主题相关不等于可答。块里出现问题的关键词，但如果块讲的是「通用做法 / 泛化概念」，"
    "而问题问的是某个「具体对象 / 具体入口 / 具体示例」的细节，且块里没有出现那个具体标识符"
    "（函数名 / 宏名 / 文件名 / API 名），就必须判 false（澄清）。\n"
    "- 例如问「示例程序里如何创建画布对象」，若块只讲了画布创建的通用三步流程、"
    "却没有出现示例入口函数（如 lv_example_canvas），则属于答非所问，判 false。\n"
    "- 只有块里确实包含了能直接回答该问题的具体内容（关键标识符 + 对应说明）时，才判 true。\n"
    "只输出 JSON：{\"confident\": 布尔值, \"reason\": \"一句话\"}\n"
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}\n{blocks}"
)

_CLARIFY_PROMPT_TEMPLATE = (
    "你是技术文档检索助手。用户的问题在检索结果中存在歧义，需要向用户澄清其真实意图。\n"
    "基于下面的检索块，生成 2-4 个候选「意图方向/子问题」，每个方向必须 grounded 在检索块上"
    "（即检索块里确实存在对应内容），用中文短语表达，并尽量带上关键英文标识符"
    "（函数名/宏名/文件名/API 名），方便后续重检索。\n"
    "直接输出一个 JSON 字符串数组，每个元素是一个候选方向（字符串）。"
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}\n{blocks}"
)

_MAX_BLOCK_CHARS = 400  # 单个子块塞进提示词的上限（字符）
_MAX_CONTEXT_CHARS = 2400  # 门控 / 澄清提示词里块上下文总上限（字符）


def _run_coro(coro):
    """在任意上下文运行协程：无运行中事件循环则直接 asyncio.run；已有则开新线程跑。

    evaluate_gate/generate_clarifications 既可能被同步脚本（eval/离线复测）调用，
    也可能被异步链路（qa_service.ask_question 在事件循环内）调用；后者若直接 asyncio.run
    会触发「cannot be called from a running event loop」并把协程泄漏成 never-awaited 警告。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


@dataclass(frozen=True)
class GateDecision:
    """一次门控判断的产物。"""

    action: str  # "answer"（直接答）| "clarify"（澄清）
    confident: bool
    reason: str
    source: str  # 决策来源：dual_consensus | dispersion | llm | llm_fallback | empty
    options: tuple[str, ...] = ()  # 澄清候选方向（action=="clarify" 且已生成时才有值）


def _blocks_context(sources: list[dict[str, Any]], *, max_chars: int = _MAX_CONTEXT_CHARS) -> str:
    """把 top 子块内容拼成编号块文本，供门控 / 澄清提示词使用。"""
    lines: list[str] = []
    used = 0
    for i, s in enumerate(sources[:10], 1):
        content = (s.get("content") or "").strip()
        if not content:
            continue
        line = f"[块{i}] {content[:_MAX_BLOCK_CHARS]}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def _dual_consensus(sources: list[dict[str, Any]]) -> bool:
    """top1 子块在语义（dense）与字面（sparse）两路都 rank1。"""
    if not sources:
        return False
    top = sources[0]
    return top.get("dense_rank") == 1 and top.get("sparse_rank") == 1


def _doc_concentration(sources: list[dict[str, Any]], k: int) -> float:
    """top-K 子块里最频繁文档的占比（1.0 = 全部同文档，越低越分散）。"""
    docs = [s.get("document_id") for s in sources[:k] if s.get("document_id")]
    if not docs:
        return 1.0
    return Counter(docs).most_common(1)[0][1] / len(docs)


def _parse_confident(content: str) -> dict[str, Any] | None:
    """从模型输出抠出第一个 JSON 对象，取 confident/reason。"""
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or "confident" not in parsed:
        return None
    return {"confident": bool(parsed["confident"]), "reason": str(parsed.get("reason", ""))}


def _parse_json_array(content: str) -> list[str]:
    """从模型输出抠出第一个 JSON 字符串数组，容错 markdown 代码块。"""
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("["), content.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        parsed = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x) for x in parsed if str(x).strip()]


def _gate_model(settings: Settings):
    """门控判断模型（轻任务，默认 minimax-m3.1-flash，非推理）。"""
    base_url = settings.gate_base_url or settings.deepseek_base_url
    api_key = settings.gate_api_key or settings.deepseek_api_key
    model_name = settings.gate_model or settings.deepseek_model
    ua = settings.gate_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(update={
        "deepseek_base_url": base_url,
        "deepseek_api_key": api_key,
        "deepseek_model": model_name,
        "deepseek_user_agent": ua,
    })
    return model_factory.create_model(
        temperature=settings.gate_temperature,
        settings=s,
        user_agent=ua,
        max_tokens=settings.gate_max_tokens,
    )


def _clarify_model(settings: Settings):
    """澄清生成模型（强任务，默认 V4.1 Flash 推理模型）。"""
    base_url = settings.clarify_base_url or settings.deepseek_base_url
    api_key = settings.clarify_api_key or settings.deepseek_api_key
    model_name = settings.clarify_model or settings.deepseek_model
    ua = settings.clarify_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(update={
        "deepseek_base_url": base_url,
        "deepseek_api_key": api_key,
        "deepseek_model": model_name,
        "deepseek_user_agent": ua,
    })
    return model_factory.create_model(
        temperature=settings.clarify_temperature,
        settings=s,
        user_agent=ua,
        max_tokens=settings.clarify_max_tokens,
    )


def evaluate_gate(
    sources: list[dict[str, Any]],
    *,
    query_text: str,
    settings: Settings | None = None,
) -> GateDecision:
    """分层门控：零成本信号先筛，中间地带才调 LLM。

    sources = hybrid_retrieve 返回的 top 子块（每条含 dense_rank/sparse_rank/rrf_score/
    document_id/content 等）。任何 LLM 失败都回退「直接答」，绝不阻断主链路。
    """
    settings = settings or get_settings()
    if not sources:
        return GateDecision("clarify", False, "检索未命中任何子块", "empty")

    if _dual_consensus(sources):
        return GateDecision(
            "answer", True, "top1 子块在语义与字面两路均排第一", "dual_consensus"
        )

    k = min(len(sources), settings.gate_top_k)
    conc = _doc_concentration(sources, k)
    if conc < settings.gate_doc_concentration_threshold:
        return GateDecision(
            "clarify", False,
            f"top{k} 子块跨文档分散（集中度 {conc:.2f}）", "dispersion",
        )

    # 中间地带：同文档聚集但非双路强一致 → 调 LLM 门控兜底。
    try:
        model = _gate_model(settings)
        prompt = _GATE_PROMPT_TEMPLATE.replace(
            "{question}", query_text
        ).replace("{blocks}", _blocks_context(sources))
        text, _usage = _run_coro(model_factory.invoke_text(model, prompt))
        parsed = _parse_confident(text)
    except Exception:
        return GateDecision("answer", True, "门控模型调用失败，回退直接回答", "llm_fallback")
    if parsed is None:
        return GateDecision("answer", True, "门控输出无法解析，回退直接回答", "llm_fallback")

    confident = parsed["confident"]
    if confident:
        return GateDecision("answer", True, parsed["reason"], "llm")
    return GateDecision("clarify", False, parsed["reason"], "llm")


def generate_clarifications(
    query_text: str,
    sources: list[dict[str, Any]],
    *,
    settings: Settings | None = None,
    retries: int = 2,
) -> list[str]:
    """生成 2-4 个 grounded 候选方向；失败/空结果重试后仍空则返回 []（上层退化为直接答）。"""
    settings = settings or get_settings()
    try:
        model = _clarify_model(settings)
        prompt = _CLARIFY_PROMPT_TEMPLATE.replace(
            "{question}", query_text
        ).replace("{blocks}", _blocks_context(sources))
    except Exception:
        return []
    for _ in range(retries + 1):
        try:
            text, _usage = _run_coro(model_factory.invoke_text(model, prompt))
        except Exception:
            continue
        options = _parse_json_array(text)
        if options:
            return options[:4]
    return []
