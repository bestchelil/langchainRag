"""Knowledge-base scoped tools for ReAct Agent: kb_search & graph_search."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.agent.state import ToolSpec
from backend.app.config import Settings
from backend.app.services.graph_rag import (
    extract_query_entities,
)
from backend.app.services.graph_rag import (
    graph_search as _graph_search,
)
from backend.app.services.isolated_milvus import IsolatedMilvusBackend
from backend.app.services.knowledge_embedding import OpenAICompatibleEmbeddings
from backend.app.services.knowledge_vector import search_knowledge_base
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


def build_kb_tools(
    session: Session,
    *,
    knowledge_base_ids: list[str],
    settings: Settings | None = None,
) -> list[ToolSpec]:
    """Create tools strictly scoped to the session's authorized knowledge_base_ids."""
    allowed_kbs = list(dict.fromkeys(knowledge_base_ids))

    def _can_vector_search() -> bool:
        if settings is None:
            return False
        return bool(
            getattr(settings, "embedding_base_url", "").strip()
            and getattr(settings, "embedding_api_key", "").strip()
            and getattr(settings, "isolated_milvus_uri", "").strip()
            and getattr(settings, "isolated_milvus_collection", "").strip()
        )

    def kb_search(query: str, limit: int = 5) -> dict:
        term = query.strip()
        if not term or not allowed_kbs:
            return {"hits": [], "citations": []}
        top_k = min(max(limit, 1), 20)

        if _can_vector_search() and settings is not None:
            try:
                embeddings = OpenAICompatibleEmbeddings(
                    base_url=settings.embedding_base_url,
                    api_key=settings.embedding_api_key,
                    model=settings.embedding_model,
                )
                backend = IsolatedMilvusBackend(
                    uri=settings.isolated_milvus_uri,
                    collection_name=settings.isolated_milvus_collection,
                    dimension=settings.embedding_dim,
                )
                merged_hits = []
                for kb_id in allowed_kbs:
                    kb = session.get(KnowledgeBase, kb_id)
                    model_id = (
                        kb.embedding_model_id
                        if kb is not None and kb.embedding_model_id
                        else settings.embedding_model
                    )
                    merged_hits.extend(
                        search_knowledge_base(
                            session,
                            knowledge_base_id=kb_id,
                            query=term,
                            embeddings=embeddings,
                            backend=backend,
                            dimension=settings.embedding_dim,
                            embedding_model_id=model_id,
                            top_k=top_k,
                            settings=settings,
                            expand_parents=True,
                        )
                    )
                if merged_hits:
                    merged_hits.sort(key=lambda h: h.score, reverse=True)
                    selected = merged_hits[:top_k]
                    return {
                        "hits": [
                            {
                                "chunk_id": h.chunk.id,
                                "knowledge_base_id": h.source.knowledge_base_id,
                                "filename": h.source.filename,
                                "page": h.chunk.page,
                                "score": h.score,
                                "content": h.parent_content or h.chunk.content,
                            }
                            for h in selected
                        ],
                        "citations": [
                            {
                                "chunk_id": h.chunk.id,
                                "source_id": h.source.id,
                                "filename": h.source.filename,
                                "page": h.chunk.page,
                            }
                            for h in selected
                        ],
                    }
            except Exception:
                pass  # Fallback to scoped SQL keyword search when Milvus/embedding unavailable.

        rows = session.execute(
            select(KnowledgeChunk, KnowledgeSource)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeSource.knowledge_base_id.in_(allowed_kbs),
                KnowledgeSource.status == "ready",
                or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
                KnowledgeChunk.content.contains(term, autoescape=True),
            )
            .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
            .limit(top_k)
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
        terms = extract_query_entities(entity)
        if entity.strip() not in terms:
            terms.insert(0, entity.strip())
        entities = []
        relations = []
        citations = []
        source_chunks = []
        truncation_reasons: list[str] = []
        for kb_id in allowed_kbs:
            res = _graph_search(
                session,
                knowledge_base_id=kb_id,
                query_terms=terms,
                hops=min(max(hops, 1), 3),
                limit=15,
            )
            entities.extend(res.entities)
            relations.extend(res.relations)
            source_chunks.extend(res.source_chunks)
            if res.source_chunks:
                for sc in res.source_chunks:
                    citations.append(
                        {
                            "chunk_id": sc["chunk_id"],
                            "source_id": sc["source_id"],
                            "filename": sc["filename"],
                            "page": sc.get("page"),
                            "knowledge_base_id": kb_id,
                        }
                    )
            else:
                for cid in res.chunk_ids:
                    citations.append({"chunk_id": cid, "knowledge_base_id": kb_id})
            for reason in res.meta.get("truncation_reasons", []):
                if reason not in truncation_reasons:
                    truncation_reasons.append(reason)
        payload: dict = {
            "entities": entities,
            "relations": relations,
            "source_chunks": source_chunks,
            "citations": citations,
        }
        if truncation_reasons:
            payload["truncated"] = True
            payload["truncation_reasons"] = truncation_reasons
            joined_reasons = ", ".join(truncation_reasons)
            payload["warning"] = (
                f"知识图谱结果已按预算截断（{joined_reasons}），可能未覆盖全部关联。"
            )
        return payload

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
