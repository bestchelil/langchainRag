"""知识库问答服务：混合检索（双路召回+RRF+父块展开+预算合并）→ 组装上下文 → 调用 LLM 生成回答。

检索编排在 retrieval_service.hybrid_retrieve（docs/11 Phase 5）；
LLM 调用在 model_factory（OpenAI 协议，指向配置的 DeepSeek 端点）。
生成的回答要求模型仅依据检索到的文档片段作答并标注出处，sources/context_blocks
仍随响应返回，作为用户核对事实依据的原始材料。
"""

import logging
from time import perf_counter
from typing import Any

from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services import query_gate
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.retrieval_service import build_context_text, hybrid_retrieve

logger = logging.getLogger(__name__)


class QaError(Exception):
    """知识库召回阶段的依赖异常；消息为安全、稳定的错误码。"""


SYSTEM_PROMPT = (
    "你是一名{assistant_role}。请**仅依据**下面提供的文档片段回答用户问题，"
    "不要使用片段之外的知识，不要编造文档中没有的信息。"
    "回答时在每一条结论后标注其依据的文档出处，格式为【文件名 · 父块#N · 第M页】"
    "（若片段未标注页码则省略第M页）。"
    "若提供的文档片段中找不到答案，请明确说明“未在检索到的文档中找到相关内容”。"
)


def build_qa_prompt(
    question: str, context_text: str, *, assistant_role: str = "技术文档问答助手"
) -> str:
    """组装问答提示词：系统指令 + 检索上下文 + 用户问题。"""
    if not context_text.strip():
        context_text = "（本次检索未命中任何文档片段）"
    return (
        f"{SYSTEM_PROMPT.format(assistant_role=assistant_role)}\n\n"
        f"【检索到的文档片段】\n{context_text}\n\n"
        f"【用户问题】\n{question}"
    )


async def ask_question(
    question: str,
    *,
    top_k: int = 5,
    session: Session,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """执行混合检索并调用 LLM 生成回答，返回可直接组装 AskResponse 的 dict。"""
    settings = settings or get_settings()
    started = perf_counter()

    try:
        result = hybrid_retrieve(session, question, top_k=top_k, settings=settings)
    except Exception as exc:
        logger.warning("qa status=failed error_code=RETRIEVAL_FAILED type=%s", type(exc).__name__)
        raise QaError("RETRIEVAL_FAILED") from exc

    sources = [
        {
            "document_id": s["document_id"],
            "seq": s["seq"],
            "parent_seq": s["parent_seq"],
            "content": s["content"],
            "dense_score": s["dense_score"],
            "dense_rank": s["dense_rank"],
            "sparse_score": s["sparse_score"],
            "sparse_rank": s["sparse_rank"],
            "rrf_score": s["rrf_score"],
            "rank": s["rank"],
            "block_type": s.get("block_type"),
            "page": s.get("page"),
            "bbox": s.get("bbox"),
            "anchor_id": s.get("anchor_id"),
            "source_metadata": s.get("source_metadata"),
        }
        for s in result.sources
    ]
    # filename/topic 在 _expand_parents 里已随父块补全；子块级沿用其文档信息
    doc_info = {b.document_id: (b.filename, b.topic) for b in result.context_blocks}
    for s in sources:
        filename, topic = doc_info.get(s["document_id"], (None, None))
        s["filename"] = filename
        s["topic"] = topic

    context_blocks = [
        {
            "document_id": b.document_id,
            "parent_seq": b.parent_seq,
            "filename": b.filename,
            "topic": b.topic,
            "content": b.content,
            "truncated": b.truncated,
            "hit_child_seqs": b.hit_child_seqs,
            "block_type": b.block_type,
            "page": b.page,
            "bbox": b.bbox,
            "anchor_id": b.anchor_id,
            "source_metadata": b.source_metadata,
        }
        for b in result.context_blocks
    ]

    # 澄清门控（RAC ask-or-answer）：检索后判断「直接答 or 澄清」。关闭时跳过（gate_action=None）。
    gate_action: str | None = None
    gate_reason: str | None = None
    clarifications: list[str] = []
    if settings.retrieval_gate_enabled:
        gate = query_gate.evaluate_gate(sources, query_text=question, settings=settings)
        gate_action = gate.action
        gate_reason = gate.reason
        if gate.action == "clarify":
            clarifications = query_gate.generate_clarifications(
                question, sources, settings=settings
            )
            answer_hint = (
                "这个问题在文档中可能存在多种理解，请选择您想了解的方向：\n"
                + "\n".join(f"{i}. {o}" for i, o in enumerate(clarifications, 1))
                if clarifications
                else "这个问题在文档中可能存在多种理解，请补充更具体的信息后再问。"
            )
            return {
                "answer": answer_hint,
                "status": "clarification",
                "error_code": None,
                "clarifications": clarifications,
                "gate_action": gate_action,
                "gate_reason": gate_reason,
                "sources": sources,
                "context_blocks": context_blocks,
                "context_chars": result.context_chars,
                "budget_chars": result.budget_chars,
            }

    # 组装检索上下文 → 调用 LLM 生成带出处的回答；LLM 失败时回退为状态说明。
    context_text = build_context_text(result.context_blocks)
    prompt = build_qa_prompt(question, context_text, assistant_role=settings.qa_assistant_role)
    status = "generated"
    error_code = None
    try:
        model = create_model(settings=settings)
        answer, _usage = await invoke_text(model, prompt)
        if not answer.strip():
            raise ValueError("empty model response")
    except Exception as exc:
        status = "retrieval_only"
        error_code = "GENERATION_FAILED"
        logger.warning("qa status=%s error_code=%s type=%s", status, error_code, type(exc).__name__)
        answer = (
            "回答生成暂不可用，以下仅为检索结果。\n"
            f"混合检索已命中 {len(sources)} 个子块、展开 {len(context_blocks)} 个父块，"
            f"合并上下文 {result.context_chars}/{result.budget_chars} 字符。"
            f"请以下方 sources/context_blocks 作为事实依据。"
        )

    logger.info("qa status=%s elapsed_ms=%.1f", status, (perf_counter() - started) * 1000)
    return {
        "answer": answer,
        "status": status,
        "error_code": error_code,
        "clarifications": clarifications,
        "gate_action": gate_action,
        "gate_reason": gate_reason,
        "sources": sources,
        "context_blocks": context_blocks,
        "context_chars": result.context_chars,
        "budget_chars": result.budget_chars,
    }
