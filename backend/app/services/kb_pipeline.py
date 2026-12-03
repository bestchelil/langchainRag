"""KB-level orchestration: Milvus indexing/reindex CAS, cleanup, and Celery tasks."""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Any

from celery import shared_task
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.graph_rag import delete_source_graph, extract_source_graph
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.app.services.knowledge_embedding import OpenAICompatibleEmbeddings
from backend.app.services.knowledge_vector import index_knowledge_base
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.wiki_ingest import ingest_kb_wiki_two_pass, retract_source_from_wiki
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.session import get_session_factory

logger = logging.getLogger(__name__)


def _vector_configured(settings: Settings) -> bool:
    return bool(
        getattr(settings, "embedding_base_url", "").strip()
        and getattr(settings, "embedding_api_key", "").strip()
        and getattr(settings, "isolated_milvus_uri", "").strip()
        and getattr(settings, "isolated_milvus_collection", "").strip()
    )


def build_kb_embeddings(settings: Settings) -> OpenAICompatibleEmbeddings:
    return OpenAICompatibleEmbeddings(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
    )


def build_kb_vector_backend(settings: Settings) -> IsolatedMilvusBackend:
    return IsolatedMilvusBackend(
        uri=settings.isolated_milvus_uri,
        collection_name=settings.isolated_milvus_collection,
        dimension=settings.embedding_dim,
    )


def index_kb_if_configured(
    session: Session,
    *,
    knowledge_base_id: str,
    settings: Settings,
    generation: int | None = None,
    auto_create_collection: bool = True,
) -> int | None:
    """Index ready child chunks for a KB when embedding and isolated Milvus are configured."""
    if not _vector_configured(settings):
        return None
    embeddings = build_kb_embeddings(settings)
    backend = build_kb_vector_backend(settings)
    return index_knowledge_base(
        session,
        knowledge_base_id=knowledge_base_id,
        embeddings=embeddings,
        backend=backend,
        dimension=settings.embedding_dim,
        embedding_model_id=settings.embedding_model,
        generation=generation,
        auto_create_collection=auto_create_collection,
    )


def reindex_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    settings: Settings,
) -> dict[str, int]:
    """Rebuild isolated vectors under active_generation + 1, promote CAS, prune old generation."""
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise LookupError("knowledge base not found")
    if not _vector_configured(settings):
        raise ValueError("isolated embedding or milvus is not configured")

    next_gen = int(kb.active_generation or 1) + 1
    embeddings = build_kb_embeddings(settings)
    backend = build_kb_vector_backend(settings)
    count = index_knowledge_base(
        session,
        knowledge_base_id=knowledge_base_id,
        embeddings=embeddings,
        backend=backend,
        dimension=settings.embedding_dim,
        embedding_model_id=settings.embedding_model,
        generation=next_gen,
        auto_create_collection=True,
    )
    kb.active_generation = next_gen
    session.flush()
    try:
        backend.delete_stale_generations(
            knowledge_base_id=knowledge_base_id,
            keep_generation=next_gen,
        )
    except IsolatedMilvusError:
        logger.warning("Failed pruning stale vectors for kb=%s gen=%s", knowledge_base_id, next_gen)
    return {"generation": next_gen, "indexed_count": count}


def delete_kb_source(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
    asset_root: Path | None = None,
) -> bool:
    """Delete one KnowledgeSource, its chunks, local image assets, and Milvus vectors."""
    source = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if source is None:
        return False

    if _vector_configured(settings):
        backend = build_kb_vector_backend(settings)
        try:
            backend.delete_source_vectors(
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
            )
        except IsolatedMilvusError:
            pass  # Collection may not exist yet; DB deletion stays authoritative.

    root = (asset_root or getattr(settings, "kb_asset_dir", None))
    if isinstance(root, Path):
        resolved_root = root.resolve()
        source_dir = (resolved_root / knowledge_base_id / source_id).resolve()
        if resolved_root in source_dir.parents and source_dir.is_dir():
            shutil.rmtree(source_dir, ignore_errors=True)

    retract_source_from_wiki(session, knowledge_base_id=knowledge_base_id, source_id=source_id)
    delete_source_graph(session, knowledge_base_id=knowledge_base_id, source_id=source_id)
    session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.source_id == source_id))
    session.delete(source)
    session.flush()
    return True


def _graph_enabled_for_kb(kb: KnowledgeBase | None, settings: Settings) -> bool:
    cfg = (kb.retrieval_config or {}) if kb is not None else {}
    if "graph_enabled" in cfg:
        return bool(cfg["graph_enabled"])
    return bool(getattr(settings, "kb_default_graph_enabled", False))


def _wiki_enabled_for_kb(kb: KnowledgeBase | None, settings: Settings) -> bool:
    cfg = (kb.retrieval_config or {}) if kb is not None else {}
    if "wiki_enabled" in cfg:
        return bool(cfg["wiki_enabled"])
    return bool(getattr(settings, "kb_default_wiki_enabled", False))


def process_kb_source_post_ingest(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
) -> dict[str, Any]:
    """Run synchronous post-ingest stages for a KB source (vector index, Graph/Wiki hooks)."""
    source = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if source is None or source.status == "deleted":
        return {"source_id": source_id, "indexed_count": 0, "status": "missing"}

    indexed = index_kb_if_configured(
        session,
        knowledge_base_id=knowledge_base_id,
        settings=settings,
        auto_create_collection=True,
    )
    graph_stats: dict[str, int] | None = None
    wiki_stats: dict[str, int] | None = None
    kb = session.get(KnowledgeBase, knowledge_base_id)
    has_llm = bool(getattr(settings, "deepseek_api_key", "").strip())
    if _graph_enabled_for_kb(kb, settings) and has_llm:
        model = create_model(temperature=0.1, max_tokens=2000, settings=settings)
        cfg = (kb.retrieval_config or {}) if kb is not None else {}
        etypes = cfg.get("entity_types") if isinstance(cfg.get("entity_types"), list) else None
        graph_stats = extract_source_graph(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
            entity_types=etypes,
        )
    if _wiki_enabled_for_kb(kb, settings) and has_llm:
        wiki_model = create_model(temperature=0.1, max_tokens=4000, settings=settings)

        async def _wiki_invoke(prompt: str) -> str:
            text, _ = await invoke_text(wiki_model, prompt)
            return text

        summary = asyncio.run(
            ingest_kb_wiki_two_pass(
                session,
                knowledge_base_id=knowledge_base_id,
                invoke_fn=_wiki_invoke,
                source_ids=[source_id],
            )
        )
        wiki_stats = {
            "summary_pages": summary.summary_pages,
            "created_pages": summary.created_pages,
            "updated_pages": summary.updated_pages,
        }
    source.status = "ready"
    source.error_message = None
    session.flush()
    return {
        "source_id": source_id,
        "indexed_count": indexed or 0,
        "graph": graph_stats,
        "wiki": wiki_stats,
        "status": source.status,
    }


@shared_task(bind=True, max_retries=2)
def process_kb_source_task(self: Any, knowledge_base_id: str, source_id: str) -> dict[str, Any]:
    """Async Celery worker entrypoint for KB source indexing and post-processing."""
    settings = get_settings()
    with get_session_factory()() as session:
        try:
            res = process_kb_source_post_ingest(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                settings=settings,
            )
            session.commit()
            return res
        except Exception as exc:
            session.rollback()
            src = session.get(KnowledgeSource, source_id)
            if src is not None:
                src.status = "failed"
                src.error_message = f"{type(exc).__name__}"
                session.commit()
            raise
