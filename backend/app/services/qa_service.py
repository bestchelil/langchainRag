"""知识库检索服务：混合检索（双路召回+RRF+父块展开+预算合并）→ 整理响应。

当前为检索验证模式：不构建提示词、不调用 LLM；answer 为状态说明串。
检索编排在 retrieval_service.hybrid_retrieve（docs/11 Phase 5）。
"""

from typing import Any

from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.retrieval_service import hybrid_retrieve


class QaError(Exception):
    """知识库召回阶段的依赖异常。"""


async def ask_question(
    question: str,
    *,
    top_k: int = 5,
    session: Session,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """执行混合检索，返回可直接组装 AskResponse 的 dict。"""
    settings = settings or get_settings()

    try:
        result = hybrid_retrieve(session, question, top_k=top_k, settings=settings)
    except Exception as exc:
        raise QaError(f"混合检索失败：{exc}") from exc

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
        }
        for b in result.context_blocks
    ]

    answer = (
        f"混合检索：向量+BM25 双路各召回 {max(settings.retrieval_recall_k, top_k)} 条，"
        f"RRF 融合后取 {len(sources)} 个子块，展开 {len(context_blocks)} 个父块，"
        f"合并上下文 {result.context_chars}/{result.budget_chars} 字符。未调用 LLM。"
    )
    return {
        "answer": answer,
        "sources": sources,
        "context_blocks": context_blocks,
        "context_chars": result.context_chars,
        "budget_chars": result.budget_chars,
    }
