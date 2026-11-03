"""RAG 问答服务：召回 → 拼提示词 → 生成 → 整理引用来源。

把「检索」和「生成」两条现有能力串成一次问答，供 /api/ask 调用。
路由只拿 (answer, sources)，召回/提示词/生成/引用的细节都收敛在这里。
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.vector_store import search_chunks
from backend.db.models import PolicyDocument


class QaError(Exception):
    """问答链路失败（召回 / 生成阶段的依赖异常）。"""


def _build_prompt(question: str, hits: list[dict[str, Any]]) -> str:
    """把召回分块拼成带 [编号] 的上下文，要求模型按编号引用、不知则明说。"""
    if not hits:
        context = "（知识库中暂无相关内容）"
    else:
        context = "\n\n".join(f"[{i}] {hit['content']}" for i, hit in enumerate(hits, start=1))

    return (
        "你是政务政策问答助手。请严格依据下面提供的知识库片段回答用户问题，"
        "不要使用片段之外的信息；回答时在引用处用 [编号] 标注对应片段；"
        "若知识库片段无法回答该问题，请明确说明“知识库中没有相关信息”，不要编造。\n\n"
        f"知识库片段：\n{context}\n\n"
        f"用户问题：{question}\n\n"
        "回答："
    )


async def ask_question(
    question: str,
    *,
    top_k: int = 5,
    session: Session,
    settings: Settings | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """执行一次 RAG 问答，返回 (answer, sources)。

    sources 元素：{"document_id","seq","content","score","filename","topic"}，
    其中 filename/topic 从 MySQL 补全（文档可能已被删，此时为 None）。
    """
    settings = settings or get_settings()

    # 1) 召回：把问题向量化后在 Milvus 里找最相似的 top_k 个分块。
    try:
        hits = search_chunks(question, top_k=top_k, settings=settings)
    except Exception as exc:
        raise QaError(f"向量检索失败：{exc}") from exc

    # 2) 生成：基于召回分块拼提示词，交给 DeepSeek。
    model = create_model(settings=settings)
    prompt = _build_prompt(question, hits)
    try:
        answer, _ = await invoke_text(model, prompt)
    except Exception as exc:
        raise QaError(f"模型生成失败：{exc}") from exc

    # 3) 引用：用 MySQL 补上文件名/主题，让来源可读。
    doc_ids = {hit["document_id"] for hit in hits}
    docs: dict[str, PolicyDocument] = {}
    if doc_ids:
        docs = {
            d.id: d
            for d in session.scalars(
                select(PolicyDocument).where(PolicyDocument.id.in_(doc_ids))
            ).all()
        }

    sources: list[dict[str, Any]] = []
    for hit in hits:
        doc = docs.get(hit["document_id"])
        sources.append(
            {
                "document_id": hit["document_id"],
                "seq": hit["seq"],
                "content": hit["content"],
                "score": hit["score"],
                "filename": doc.filename if doc else None,
                "topic": doc.topic if doc else None,
            }
        )

    return answer, sources
