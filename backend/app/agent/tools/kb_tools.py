"""Knowledge-base scoped tools for ReAct Agent: kb_search & graph_search."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agent.state import ToolSpec
from backend.app.services.graph_rag import graph_search as _graph_search
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


def build_kb_tools(
    session: Session,
    *,
    knowledge_base_ids: list[str],
) -> list[ToolSpec]:
    """Create tools strictly scoped to the session's authorized knowledge_base_ids."""
    allowed_kbs = list(dict.fromkeys(knowledge_base_ids))

    def kb_search(query: str, limit: int = 5) -> dict:
        term = query.strip()
        if not term or not allowed_kbs:
            return {"hits": [], "citations": []}
        rows = session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeSource.knowledge_base_id.in_(allowed_kbs),
                KnowledgeChunk.content.contains(term, autoescape=True),
            )
            .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
            .limit(min(max(limit, 1), 20))
        ).all()
        hits = []
        citations = []
        for chunk, source in rows:
            hits.append(
                {
                    "chunk_id": chunk.id,
                    "knowledge_base_id": source.knowledge_base_id,
                    "filename": source.filename,
                    "page": chunk.page,
                    "content": chunk.content,
                }
            )
            citations.append(
                {
                    "chunk_id": chunk.id,
                    "source_id": source.id,
                    "filename": source.filename,
                    "page": chunk.page,
                }
            )
        return {"hits": hits, "citations": citations}

    def graph_search(entity: str, hops: int = 2) -> dict:
        if not entity.strip() or not allowed_kbs:
            return {"entities": [], "relations": [], "citations": []}
        entities = []
        relations = []
        citations = []
        for kb_id in allowed_kbs:
            res = _graph_search(
                session,
                knowledge_base_id=kb_id,
                query_terms=[entity],
                hops=min(max(hops, 1), 3),
                limit=15,
            )
            entities.extend(res.entities)
            relations.extend(res.relations)
            for cid in res.chunk_ids:
                citations.append({"chunk_id": cid, "knowledge_base_id": kb_id})
        return {"entities": entities, "relations": relations, "citations": citations}

    return [
        ToolSpec(
            name="kb_search",
            description="在授权的知识库中按关键词或短语检索文档片段。",
            parameters={"query": "string", "limit": "integer (default 5)"},
            fn=kb_search,
        ),
        ToolSpec(
            name="graph_search",
            description="在授权知识库的知识图谱中检索实体及多跳关联关系。",
            parameters={"entity": "string", "hops": "integer (default 2)"},
            fn=graph_search,
        ),
    ]
