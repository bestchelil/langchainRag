"""KB-level orchestration: source locks, incremental indexing, reindex CAS, and Celery tasks."""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from celery import shared_task
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.graph_rag import (
    delete_source_graph,
    extract_source_graph,
    rebuild_kb_graph,
)
from backend.app.services.ingestion.pipeline import parse_and_chunk_staged_source
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)
from backend.app.services.knowledge_vector import (
    KnowledgeVectorError,
    index_knowledge_base,
    index_source_chunks,
)
from backend.app.services.model_factory import create_model
from backend.app.services.wiki import (
    enqueue_kb_wiki_sync,
    is_wiki_auto_sync_enabled_for_kb,
    mark_wiki_stale_for_source,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.session import get_session_factory
from backend.docparser import (
    DocumentTooLargeError,
    InvalidDocumentError,
    ParsedImage,
    RemoteParserError,
    UnsupportedFormatError,
)

logger = logging.getLogger(__name__)

_PROCESS_LOCKS_GUARD = threading.Lock()
_ACTIVE_SOURCE_LOCKS: set[str] = set()

_UNRECOVERABLE_ERRORS = (
    InvalidDocumentError,
    UnsupportedFormatError,
    DocumentTooLargeError,
    FileNotFoundError,
    ValueError,
)
_RECOVERABLE_ERRORS = (
    RemoteParserError,
    KnowledgeEmbeddingError,
    KnowledgeVectorError,
    IsolatedMilvusError,
)


class SourceBusyError(RuntimeError):
    """Another worker or request currently holds the processing lock for this source."""


class SourceDeletionError(RuntimeError):
    """Failed to remove source vectors from an external vector store safely."""


class PipelineStageError(RuntimeError):
    """Error wrapper carrying the pipeline stage where failure happened."""

    def __init__(self, stage: str, cause: Exception) -> None:
        super().__init__(str(cause))
        self.stage = stage
        self.cause = cause


@contextmanager
def source_lock(session: Session, source_id: str) -> Iterator[None]:
    """Acquire non-blocking exclusive lock for one KnowledgeSource across MySQL or tests."""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    lock_key = f"kb_src_{source_id}"[:64]

    if dialect_name == "mysql":
        acquired = session.execute(
            text("SELECT GET_LOCK(:lock_key, 0)"),
            {"lock_key": lock_key},
        ).scalar()
        if acquired != 1:
            raise SourceBusyError(f"source {source_id} is currently busy")
        try:
            yield
        finally:
            try:
                session.execute(
                    text("SELECT RELEASE_LOCK(:lock_key)"),
                    {"lock_key": lock_key},
                )
            except Exception:
                logger.warning("Failed releasing MySQL lock for source=%s", source_id)
        return

    with _PROCESS_LOCKS_GUARD:
        if source_id in _ACTIVE_SOURCE_LOCKS:
            raise SourceBusyError(f"source {source_id} is currently busy")
        _ACTIVE_SOURCE_LOCKS.add(source_id)
    try:
        yield
    finally:
        with _PROCESS_LOCKS_GUARD:
            _ACTIVE_SOURCE_LOCKS.discard(source_id)


def _vector_configured(settings: Settings) -> bool:
    return bool(
        str(getattr(settings, "embedding_base_url", "") or "").strip()
        and str(getattr(settings, "embedding_api_key", "") or "").strip()
        and str(getattr(settings, "isolated_milvus_uri", "") or "").strip()
        and str(getattr(settings, "isolated_milvus_collection", "") or "").strip()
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
    """Index all ready child chunks for a KB when embedding and isolated Milvus are configured."""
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


def index_source_if_configured(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
    generation: int | None = None,
    auto_create_collection: bool = True,
) -> int | None:
    """Incrementally index child chunks for a single source when vector services are configured."""
    if not _vector_configured(settings):
        return None
    embeddings = build_kb_embeddings(settings)
    backend = build_kb_vector_backend(settings)
    return index_source_chunks(
        session,
        knowledge_base_id=knowledge_base_id,
        source_id=source_id,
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


def _is_missing_collection_error(exc: IsolatedMilvusError) -> bool:
    return "does not exist" in str(exc).lower()


def delete_kb_source(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
    asset_root: Path | None = None,
) -> bool:
    """Delete one KnowledgeSource, its chunks, local assets, Graph edges, and Milvus vectors."""
    source = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if source is None:
        return False

    with source_lock(session, source_id):
        source.status = "deleting"
        session.flush()

        if _vector_configured(settings):
            backend = build_kb_vector_backend(settings)
            try:
                backend.delete_source_vectors(
                    knowledge_base_id=knowledge_base_id,
                    source_id=source_id,
                )
            except IsolatedMilvusError as exc:
                if not _is_missing_collection_error(exc):
                    raise SourceDeletionError(f"failed deleting vectors: {exc}") from exc

        root = asset_root or getattr(settings, "kb_asset_dir", None)
        if isinstance(root, Path):
            resolved_root = root.resolve()
            source_dir = (resolved_root / knowledge_base_id / source_id).resolve()
            if resolved_root in source_dir.parents and source_dir.is_dir():
                shutil.rmtree(source_dir, ignore_errors=True)

        mark_wiki_stale_for_source(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            purge_evidence=True,
        )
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


def _format_error_summary(exc: Exception) -> str:
    msg = str(exc).strip()
    summary = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return summary[:500]


def run_kb_source_pipeline(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
    engine: str | None = None,
    vlm_fn: Callable[[ParsedImage], str] | None = None,
    force_reparse: bool = False,
) -> dict[str, Any]:
    """Run locked single-source pipeline: (parsing -> chunked) -> indexing -> (graph) -> ready."""
    with source_lock(session, source_id):
        source = session.scalar(
            select(KnowledgeSource).where(
                KnowledgeSource.id == source_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
            )
        )
        if source is None or source.status == "deleted":
            return {"source_id": source_id, "indexed_count": 0, "status": "missing"}

        kb = session.get(KnowledgeBase, knowledge_base_id)
        asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))

        has_chunks = (
            session.scalar(
                select(KnowledgeChunk.id)
                .where(KnowledgeChunk.source_id == source_id)
                .limit(1)
            )
            is not None
        )
        can_resume_indexing = (
            not force_reparse
            and has_chunks
            and (
                source.status in {"chunked", "indexing"}
                or (source.status == "failed" and source.failed_stage == "indexing")
            )
        )

        stage = "parsing"
        try:
            if not can_resume_indexing:
                parse_and_chunk_staged_source(
                    session,
                    kb=kb,
                    source=source,
                    settings=settings,
                    asset_root=asset_root,
                    engine=engine,
                    vlm_fn=vlm_fn,
                )
                # Checkpoint chunked state & KnowledgeChunk rows so indexing retries
                # never lose parsed chunks on rollback.
                session.commit()

            stage = "indexing"
            source.status = "indexing"
            source.failed_stage = None
            source.error_message = None
            session.flush()
            indexed = index_source_if_configured(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                settings=settings,
                auto_create_collection=True,
            )
            source.indexed_chunk_count = int(indexed or 0)

            stage = "graph"
            graph_stats: dict[str, int] | None = None
            has_llm = bool(str(getattr(settings, "deepseek_api_key", "") or "").strip())
            if _graph_enabled_for_kb(kb, settings) and has_llm:
                source.graph_status = "building"
                source.graph_error = None
                session.flush()
                try:
                    model = create_model(temperature=0.1, max_tokens=2000, settings=settings)
                    cfg = (kb.retrieval_config or {}) if kb is not None else {}
                    etypes = (
                        cfg.get("entity_types")
                        if isinstance(cfg.get("entity_types"), list)
                        else None
                    )
                    graph_stats = extract_source_graph(
                        session,
                        knowledge_base_id=knowledge_base_id,
                        source_id=source_id,
                        invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
                        entity_types=etypes,
                    )
                    source.graph_status = "ready"
                    source.graph_error = None
                except Exception as g_exc:
                    # 图谱抽取失败与 RAG 向量状态解耦：保留向量就绪可检索，记录 graph_status=failed
                    logger.warning(
                        "Graph extraction failed for source=%s without blocking RAG: %s",
                        source_id,
                        g_exc,
                    )
                    source.graph_status = "failed"
                    source.graph_error = _format_error_summary(g_exc)
            else:
                source.graph_status = "none"
                source.graph_error = None

            source.status = "ready"
            source.failed_stage = None
            source.error_message = None
            session.flush()
            return {
                "source_id": source_id,
                "parent_count": int(source.parent_count or 0),
                "child_count": int(source.child_count or 0),
                "indexed_count": int(source.indexed_chunk_count or 0),
                "graph": graph_stats,
                "graph_status": source.graph_status,
                "status": source.status,
                "parser_engine": source.parser_engine,
            }
        except Exception as exc:
            raise PipelineStageError(stage, exc) from exc


def mark_source_failed(
    session: Session,
    *,
    source_id: str,
    stage: str,
    exc: Exception,
) -> None:
    """Persist failed status and stage on a KnowledgeSource after rollback."""
    src = session.get(KnowledgeSource, source_id)
    if src is not None and src.status != "deleted":
        src.status = "failed"
        src.failed_stage = stage[:24]
        src.error_message = _format_error_summary(exc)


def process_kb_source_post_ingest(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
) -> dict[str, Any]:
    """Compatibility wrapper running the locked single-source post-ingest pipeline."""
    try:
        return run_kb_source_pipeline(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            settings=settings,
        )
    except PipelineStageError as wrapper:
        raise wrapper.cause from wrapper


@shared_task(bind=True, max_retries=3)
def process_kb_source_task(
    self: Any,
    knowledge_base_id: str,
    source_id: str,
    engine: str | None = None,
) -> dict[str, Any]:
    """Async Celery worker entrypoint with busy backoff, error classification, and failed_stage."""
    settings = get_settings()
    with get_session_factory()() as session:
        try:
            res = run_kb_source_pipeline(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                settings=settings,
                engine=engine,
            )
            session.commit()
            if res.get("status") == "ready":
                try:
                    kb = session.get(KnowledgeBase, knowledge_base_id)
                    if is_wiki_auto_sync_enabled_for_kb(kb, settings):
                        enqueue_kb_wiki_sync(knowledge_base_id, source_id=source_id)
                except Exception as exc:
                    logger.warning(
                        "Post-ready Auto-Wiki trigger failed safely for kb=%s source=%s: %s",
                        knowledge_base_id,
                        source_id,
                        exc,
                    )
            return res
        except SourceBusyError as exc:
            session.rollback()
            retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
            max_retries = int(getattr(self, "max_retries", 0) or 0)
            if retries < max_retries and callable(getattr(self, "retry", None)):
                raise self.retry(exc=exc, countdown=10) from exc
            mark_source_failed(session, source_id=source_id, stage="queue", exc=exc)
            session.commit()
            raise
        except PipelineStageError as wrapper:
            session.rollback()
            cause = wrapper.cause
            stage = wrapper.stage
            retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
            max_retries = int(getattr(self, "max_retries", 0) or 0)
            if isinstance(cause, _UNRECOVERABLE_ERRORS):
                mark_source_failed(session, source_id=source_id, stage=stage, exc=cause)
                session.commit()
                raise cause from wrapper
            if isinstance(cause, _RECOVERABLE_ERRORS) and retries < max_retries:
                if callable(getattr(self, "retry", None)):
                    countdown = min(300, 15 * (2**retries))
                    raise self.retry(exc=cause, countdown=countdown) from cause
            mark_source_failed(session, source_id=source_id, stage=stage, exc=cause)
            session.commit()
            raise cause from wrapper
        except Exception as exc:
            session.rollback()
            mark_source_failed(session, source_id=source_id, stage="queue", exc=exc)
            session.commit()
            raise


@shared_task(bind=True, max_retries=2)
def rebuild_kb_graph_task(self: Any, knowledge_base_id: str) -> dict[str, Any]:
    """Celery 异步任务：重建整个知识库的实体关系图谱与证据关联表。"""
    settings = get_settings()
    with get_session_factory()() as session:
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            return {"knowledge_base_id": knowledge_base_id, "status": "missing"}
        if not str(getattr(settings, "deepseek_api_key", "") or "").strip():
            raise RuntimeError("LLM 未配置，无法执行异步图谱重建")
        model = create_model(temperature=0.1, max_tokens=2000, settings=settings)
        cfg = kb.retrieval_config or {}
        raw_types = cfg.get("entity_types")
        entity_types = raw_types if isinstance(raw_types, list) else None
        stats = rebuild_kb_graph(
            session,
            knowledge_base_id=knowledge_base_id,
            invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
            entity_types=entity_types,
        )
        session.commit()
        return {"knowledge_base_id": knowledge_base_id, **stats}
