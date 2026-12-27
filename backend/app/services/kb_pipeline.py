"""知识库级编排：来源锁、增量索引、CAS 重建索引与 Celery 异步任务。"""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from celery import shared_task
from sqlalchemy import Connection, delete, select, text
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.graph_rag import (
    DEFAULT_GRAPH_CHUNK_RATIO,
    DEFAULT_GRAPH_EXTRACTION_CONCURRENCY,
    DEFAULT_GRAPH_EXTRACTION_MODE,
    DEFAULT_GRAPH_EXTRACTION_UNIT,
    delete_source_graph,
    extract_source_graph,
    get_graph_store,
    parse_extract_config,
    rebuild_kb_graph,
)
from backend.app.services.ingestion.pipeline import parse_and_chunk_staged_source
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.app.services.jobs import (
    JobCancelledError,
    JobProgressReporter,
    create_kb_job,
    find_active_kb_job,
    is_kb_job_terminal,
)
from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)
from backend.app.services.knowledge_vector import (
    KnowledgeVectorError,
    index_knowledge_base,
    index_source_chunks,
)
from backend.app.services.model_factory import (
    build_task_chat_model,
    create_model,
    has_graph_llm_configured,
)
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
_KB_GRAPH_LOCKS: dict[str, threading.Lock] = {}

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
    """其他 Worker 或请求当前正持有该来源的处理锁。"""


class SourceDeletionError(RuntimeError):
    """无法安全地从外部向量库移除该来源的向量。"""


class PipelineStageError(RuntimeError):
    """携带失败所处流水线阶段的异常包装。"""

    def __init__(self, stage: str, cause: Exception) -> None:
        super().__init__(str(cause))
        self.stage = stage
        self.cause = cause


@contextmanager
def source_lock(session: Session, source_id: str) -> Iterator[None]:
    """为单个 KnowledgeSource 获取非阻塞排他锁（兼容 MySQL 与测试环境）。"""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    lock_key = f"kb_src_{source_id}"[:64]

    if dialect_name == "mysql":
        # 独立 AUTOCOMMIT 连接持有 GET_LOCK，避免业务 session.commit() 释放或切换底层连接
        engine = bind.engine if isinstance(bind, Connection) else bind
        with engine.connect() as lock_conn:
            ac_conn = lock_conn.execution_options(isolation_level="AUTOCOMMIT")
            acquired = ac_conn.execute(
                text("SELECT GET_LOCK(:lock_key, 0)"),
                {"lock_key": lock_key},
            ).scalar()
            if acquired != 1:
                raise SourceBusyError(f"source {source_id} is currently busy")
            try:
                yield
            finally:
                try:
                    ac_conn.execute(
                        text("SELECT RELEASE_LOCK(:lock_key)"),
                        {"lock_key": lock_key},
                    )
                except Exception:
                    logger.warning("释放来源 MySQL 锁失败 source=%s", source_id)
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


@contextmanager
def kb_graph_lock(
    session: Session,
    knowledge_base_id: str,
    *,
    timeout_sec: int = 600,
) -> Iterator[None]:
    """按知识库串行化跨 Worker/线程的 GraphStore 写入，防止 MySQL 1213 死锁。"""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    lock_key = f"kb_graph_{knowledge_base_id}"[:64]

    if dialect_name == "mysql":
        engine = bind.engine if isinstance(bind, Connection) else bind
        with engine.connect() as lock_conn:
            ac_conn = lock_conn.execution_options(isolation_level="AUTOCOMMIT")
            acquired = ac_conn.execute(
                text("SELECT GET_LOCK(:lock_key, :timeout_sec)"),
                {"lock_key": lock_key, "timeout_sec": max(0, int(timeout_sec))},
            ).scalar()
            if acquired != 1:
                raise TimeoutError(
                    f"timed out waiting for KB graph lock: {knowledge_base_id}"
                )
            try:
                yield
            finally:
                try:
                    ac_conn.execute(
                        text("SELECT RELEASE_LOCK(:lock_key)"),
                        {"lock_key": lock_key},
                    )
                except Exception:
                    logger.warning("释放图谱 MySQL 锁失败 kb=%s", knowledge_base_id)
        return

    with _PROCESS_LOCKS_GUARD:
        lock = _KB_GRAPH_LOCKS.setdefault(knowledge_base_id, threading.Lock())
    acquired_local = lock.acquire(timeout=max(0.0, float(timeout_sec)))
    if not acquired_local:
        raise TimeoutError(f"timed out waiting for KB graph lock: {knowledge_base_id}")
    try:
        yield
    finally:
        lock.release()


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
        batch_size=int(getattr(settings, "embedding_batch_size", 10)),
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
    on_progress: Callable[[str, int, int], None] | None = None,
) -> int | None:
    """在配置了 Embedding 与隔离 Milvus 时，为知识库下全部就绪子切片建索引。"""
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
        on_progress=on_progress,
    )


def index_source_if_configured(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    settings: Settings,
    generation: int | None = None,
    auto_create_collection: bool = True,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> int | None:
    """在配置了向量服务时，增量索引单个来源的子切片。"""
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
        on_progress=on_progress,
    )


def reindex_knowledge_base(
    session: Session,
    *,
    knowledge_base_id: str,
    settings: Settings,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, int]:
    """在 active_generation + 1 下重建隔离向量、CAS 切换代数并清理旧代数向量。"""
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
        on_progress=on_progress,
    )
    kb.active_generation = next_gen
    session.flush()
    try:
        backend.delete_stale_generations(
            knowledge_base_id=knowledge_base_id,
            keep_generation=next_gen,
        )
    except IsolatedMilvusError:
        logger.warning("清理过期向量失败 kb=%s gen=%s", knowledge_base_id, next_gen)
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
    """删除单个 KnowledgeSource 及其切片、本地资产、图谱边与 Milvus 向量。"""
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


def _make_graph_model_and_invoker(
    settings: Settings,
) -> tuple[
    Callable[[str], str],
    Callable[[list[dict[str, str]]], tuple[str, str | None]],
]:
    model = build_task_chat_model(
        settings,
        prefix="graph_extraction",
        create_model_fn=create_model,
    )

    def _invoke(prompt: str) -> str:
        return str(getattr(model.invoke([prompt]), "content", ""))

    def _invoke_messages(messages: list[dict[str, str]]) -> tuple[str, str | None]:
        lc_msgs = [(m.get("role", "user"), m.get("content", "")) for m in messages]
        resp = model.invoke(lc_msgs)
        content = str(getattr(resp, "content", resp))
        meta = getattr(resp, "response_metadata", None) or {}
        finish_reason = meta.get("finish_reason") if isinstance(meta, dict) else None
        return content, str(finish_reason) if finish_reason is not None else None

    return _invoke, _invoke_messages


def _graph_chunk_ratio_for_kb(kb: KnowledgeBase | None) -> float:
    cfg = (kb.retrieval_config or {}) if kb is not None else {}
    raw = cfg.get("graph_chunk_ratio", DEFAULT_GRAPH_CHUNK_RATIO)
    try:
        return max(0.05, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_GRAPH_CHUNK_RATIO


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
    progress_reporter: JobProgressReporter | None = None,
) -> dict[str, Any]:
    """执行带锁单来源流水线：(parsing -> chunked) -> indexing -> (graph) -> ready。"""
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
        filename = source.filename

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

        has_llm = has_graph_llm_configured(settings)
        will_build_graph = _graph_enabled_for_kb(kb, settings) and has_llm
        embed_span = 55.0 if will_build_graph else 65.0
        upsert_base = 20.0 + embed_span
        upsert_span = 10.0 if will_build_graph else 15.0

        stage = "parsing"
        try:
            if not can_resume_indexing:
                # 先提交 parsing 状态，确保大文件解析期间列表/轮询能实时看到「解析中」
                source.status = "parsing"
                source.failed_stage = None
                source.error_message = None
                session.commit()
                if progress_reporter is not None:
                    progress_reporter.update(
                        stage="parsing",
                        current=0,
                        total=0,
                        percent=5,
                        message=f"正在解析文档：{filename}",
                        metrics={"filename": filename},
                        force=True,
                    )
                parse_and_chunk_staged_source(
                    session,
                    kb=kb,
                    source=source,
                    settings=settings,
                    asset_root=asset_root,
                    engine=engine,
                    vlm_fn=vlm_fn,
                )
                # 先持久化 chunked 状态与 KnowledgeChunk 行，确保索引重试时
                # 回滚不会丢失已解析好的切片。
                session.commit()
                if progress_reporter is not None:
                    progress_reporter.update(
                        stage="chunked",
                        current=0,
                        total=int(source.child_count or 0),
                        percent=20,
                        message=(
                            f"切分完成：{int(source.parent_count or 0)} 父块 / "
                            f"{int(source.child_count or 0)} 子块"
                        ),
                        metrics={
                            "filename": filename,
                            "parent_count": int(source.parent_count or 0),
                            "child_count": int(source.child_count or 0),
                        },
                        force=True,
                    )

            stage = "indexing"
            source.status = "indexing"
            source.failed_stage = None
            source.error_message = None
            # 提交 indexing 状态，避免向量化耗时数分钟期间前端仍停留在「已切分」
            session.commit()

            def _on_vec_progress(vec_stage: str, done: int, total: int) -> None:
                if progress_reporter is None:
                    return
                frac = (done / total) if total > 0 else 1.0
                if vec_stage == "embedding":
                    pct = 20.0 + frac * embed_span
                    msg = f"向量化 {filename}：{done}/{total} 子块"
                else:
                    pct = upsert_base + frac * upsert_span
                    msg = f"写入向量库 {filename}：{done}/{total} 子块"
                progress_reporter.update(
                    stage=vec_stage,
                    current=done,
                    total=total,
                    percent=pct,
                    message=msg,
                    metrics={"filename": filename, "indexed_count": done},
                    eta_current=done,
                    eta_total=total,
                )

            if progress_reporter is not None:
                progress_reporter.update(
                    stage="embedding",
                    current=0,
                    total=int(source.child_count or 0),
                    percent=20,
                    message=f"开始向量化：{filename}（共 {int(source.child_count or 0)} 子块）",
                    metrics={"filename": filename},
                    force=True,
                )
            indexed = index_source_if_configured(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                settings=settings,
                auto_create_collection=True,
                on_progress=_on_vec_progress if progress_reporter is not None else None,
            )
            source.indexed_chunk_count = int(indexed or 0)
            # 先持久化向量就绪状态：后续图谱构建失败/死锁绝不能回滚或掩盖已就绪的 RAG 向量
            source.status = "ready"
            source.failed_stage = None
            source.error_message = None
            session.commit()

            stage = "graph"
            graph_stats: dict[str, int] | None = None
            graph_partial_failed = False
            if will_build_graph:
                try:
                    # 同一知识库内串行写入 kg_entity/kg_relation，避免并发入库触发 MySQL 1213 死锁
                    with kb_graph_lock(session, knowledge_base_id):
                        source.graph_status = "building"
                        source.graph_error = None
                        session.commit()
                        if progress_reporter is not None:
                            progress_reporter.update(
                                stage="graph_extract",
                                current=0,
                                total=0,
                                percent=85,
                                message=f"向量已就绪，开始抽取图谱：{filename}",
                                metrics={
                                    "filename": filename,
                                    "indexed_count": int(source.indexed_chunk_count or 0),
                                },
                                force=True,
                            )
                        invoke_fn, invoke_messages_fn = _make_graph_model_and_invoker(settings)
                        cfg = (kb.retrieval_config or {}) if kb is not None else {}
                        ext_cfg = parse_extract_config(
                            cfg,
                            default_enabled=bool(
                                getattr(settings, "kb_default_graph_enabled", False)
                            ),
                            default_mode=str(
                                getattr(
                                    settings,
                                    "graph_extraction_mode",
                                    DEFAULT_GRAPH_EXTRACTION_MODE,
                                )
                            ),
                        )
                        etypes = (
                            cfg.get("entity_types")
                            if isinstance(cfg.get("entity_types"), list)
                            else None
                        )

                        def _on_graph_progress(
                            done: int,
                            target: int,
                            failed: int,
                            ents: int,
                            rels: int,
                        ) -> None:
                            if progress_reporter is None:
                                return
                            frac = (done / target) if target > 0 else 1.0
                            progress_reporter.update(
                                stage="graph_extract",
                                current=done,
                                total=target,
                                percent=85.0 + frac * 14.0,
                                message=(
                                    f"抽取图谱 {filename}：{done}/{target} 块"
                                    f"（{ents} 实体 / {rels} 关系）"
                                ),
                                metrics={
                                    "filename": filename,
                                    "entities": ents,
                                    "relations": rels,
                                    "failed_chunks": failed,
                                },
                                eta_current=done,
                                eta_total=target,
                            )

                        graph_stats = extract_source_graph(
                            session,
                            knowledge_base_id=knowledge_base_id,
                            source_id=source_id,
                            invoke_fn=invoke_fn,
                            invoke_messages_fn=invoke_messages_fn,
                            entity_types=etypes,
                            chunk_ratio=_graph_chunk_ratio_for_kb(kb),
                            extraction_mode=ext_cfg.extraction_mode,
                            extraction_unit=str(
                                getattr(
                                    settings,
                                    "graph_extraction_unit",
                                    DEFAULT_GRAPH_EXTRACTION_UNIT,
                                )
                            ),
                            concurrency=int(
                                getattr(
                                    settings,
                                    "graph_extraction_concurrency",
                                    DEFAULT_GRAPH_EXTRACTION_CONCURRENCY,
                                )
                            ),
                            extract_config=ext_cfg,
                            graph_store=get_graph_store(session, settings),
                            on_progress=(
                                _on_graph_progress if progress_reporter is not None else None
                            ),
                        )
                        source.graph_status = "ready"
                        source.graph_error = None
                        session.commit()
                except JobCancelledError:
                    session.rollback()
                    refreshed = session.get(KnowledgeSource, source_id)
                    if refreshed is not None:
                        refreshed.status = "ready"
                        refreshed.graph_status = "failed"
                        refreshed.graph_error = "图谱构建已取消"
                        session.commit()
                    raise
                except Exception as g_exc:
                    # 图谱抽取失败与 RAG 状态解耦：先 rollback 避免 PendingRollbackError
                    logger.warning(
                        "来源图谱抽取失败（不阻塞 RAG 流程）source=%s：%s",
                        source_id,
                        g_exc,
                    )
                    graph_partial_failed = True
                    session.rollback()
                    refreshed = session.get(KnowledgeSource, source_id)
                    if refreshed is not None:
                        refreshed.status = "ready"
                        refreshed.failed_stage = None
                        refreshed.error_message = None
                        refreshed.graph_status = "failed"
                        refreshed.graph_error = _format_error_summary(g_exc)
                        session.commit()
                        source = refreshed
            else:
                source.graph_status = "none"
                source.graph_error = None
                session.commit()

            return {
                "source_id": source_id,
                "parent_count": int(source.parent_count or 0),
                "child_count": int(source.child_count or 0),
                "indexed_count": int(source.indexed_chunk_count or 0),
                "graph": graph_stats,
                "graph_status": source.graph_status,
                "graph_partial_failed": graph_partial_failed,
                "status": source.status,
                "parser_engine": source.parser_engine,
            }
        except JobCancelledError:
            raise
        except Exception as exc:
            raise PipelineStageError(stage, exc) from exc


def mark_source_failed(
    session: Session,
    *,
    source_id: str,
    stage: str,
    exc: Exception,
) -> None:
    """在事务回滚后持久化 KnowledgeSource 的失败状态与失败阶段。"""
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
    """兼容包装：执行带锁的单来源入库后处理流水线。"""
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
    job_id: str | None = None,
) -> dict[str, Any]:
    """Celery 异步任务入口：支持锁冲突退避、错误分类与 failed_stage 记录。"""
    settings = get_settings()
    reporter: JobProgressReporter | None = None
    with get_session_factory()() as session:
        existing = session.scalar(
            select(KnowledgeSource).where(
                KnowledgeSource.id == source_id,
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
            )
        )
        if existing is None or existing.status == "deleted":
            if job_id:
                JobProgressReporter(job_id).fail("来源文档不存在或已删除", message="来源文档不存在")
            return {"source_id": source_id, "indexed_count": 0, "status": "missing"}
        if existing.status == "ready":
            # 幂等保护：防止 Celery 重投旧任务重复切分导致 Milvus chunk_id 错位
            logger.info(
                "来源已处于 ready 状态，跳过重复执行的 process_kb_source_task source=%s",
                source_id,
            )
            if job_id:
                JobProgressReporter(job_id).complete(
                    message=f"「{existing.filename}」已就绪（跳过重复执行）",
                    metrics={"filename": existing.filename},
                )
            return {
                "source_id": source_id,
                "parent_count": int(existing.parent_count or 0),
                "child_count": int(existing.child_count or 0),
                "indexed_count": int(existing.indexed_chunk_count or 0),
                "graph_status": existing.graph_status,
                "status": "ready",
                "parser_engine": existing.parser_engine,
                "skipped": True,
            }

        active_job_id = job_id
        if not active_job_id:
            active = find_active_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                job_type="ingest",
                source_id=source_id,
            )
            if active is not None:
                active_job_id = active.id
            else:
                created = create_kb_job(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=source_id,
                    job_type="ingest",
                    stage="queued",
                    message=f"准备处理文档：{existing.filename}",
                    metrics={"filename": existing.filename},
                )
                session.commit()
                active_job_id = created.id
        reporter = JobProgressReporter(active_job_id)
        try:
            reporter.start(
                stage="parsing",
                message=f"开始处理：{existing.filename}",
                metrics={"filename": existing.filename},
            )
            res = run_kb_source_pipeline(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                settings=settings,
                engine=engine,
                progress_reporter=reporter,
            )
            session.commit()
            partial_graph = bool(res.get("graph_partial_failed"))
            reporter.complete(
                message=(
                    f"「{existing.filename}」向量已就绪，但图谱构建失败（可稍后重试）"
                    if partial_graph
                    else (
                        f"「{existing.filename}」入库完成"
                        f"（{res.get('indexed_count', 0)} 向量）"
                    )
                ),
                metrics={
                    "filename": existing.filename,
                    "parent_count": int(res.get("parent_count", 0)),
                    "child_count": int(res.get("child_count", 0)),
                    "indexed_count": int(res.get("indexed_count", 0)),
                    "graph_status": res.get("graph_status"),
                },
                partial=partial_graph,
            )
            if res.get("status") == "ready":
                try:
                    kb = session.get(KnowledgeBase, knowledge_base_id)
                    if is_wiki_auto_sync_enabled_for_kb(kb, settings):
                        enqueue_kb_wiki_sync(knowledge_base_id, source_id=source_id)
                except Exception as exc:
                    logger.warning(
                        "ready 后触发 Auto-Wiki 失败（已安全忽略）kb=%s source=%s：%s",
                        knowledge_base_id,
                        source_id,
                        exc,
                    )
            return res
        except JobCancelledError:
            session.rollback()
            refreshed = session.get(KnowledgeSource, source_id)
            if refreshed is not None and refreshed.status not in {"ready", "deleted"}:
                refreshed.status = "failed"
                refreshed.failed_stage = "cancelled"
                refreshed.error_message = "任务已手动取消"
                session.commit()
            reporter.cancel(message=f"「{existing.filename}」入库任务已安全取消")
            return {"source_id": source_id, "status": "cancelled", "job_id": active_job_id}
        except SourceBusyError as exc:
            session.rollback()
            retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
            max_retries = int(getattr(self, "max_retries", 0) or 0)
            if retries < max_retries and callable(getattr(self, "retry", None)):
                reporter.update(
                    stage="queued",
                    message=f"文档正在处理中，10 秒后重试 ({retries + 1}/{max_retries})",
                    force=True,
                    check_cancel=False,
                )
                raise self.retry(exc=exc, countdown=10) from exc
            mark_source_failed(session, source_id=source_id, stage="queue", exc=exc)
            session.commit()
            reporter.fail(_format_error_summary(exc), message=f"「{existing.filename}」入库失败")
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
                reporter.fail(
                    _format_error_summary(cause),
                    message=f"「{existing.filename}」在 {stage} 阶段失败",
                )
                raise cause from wrapper
            if isinstance(cause, _RECOVERABLE_ERRORS) and retries < max_retries:
                if callable(getattr(self, "retry", None)):
                    countdown = min(300, 15 * (2**retries))
                    reporter.update(
                        stage=stage,
                        message=f"暂时性错误，{countdown}s 后重试 ({retries + 1}/{max_retries})",
                        force=True,
                        check_cancel=False,
                    )
                    raise self.retry(exc=cause, countdown=countdown) from cause
            mark_source_failed(session, source_id=source_id, stage=stage, exc=cause)
            session.commit()
            reporter.fail(
                _format_error_summary(cause),
                message=f"「{existing.filename}」在 {stage} 阶段失败",
            )
            raise cause from wrapper
        except Exception as exc:
            session.rollback()
            mark_source_failed(session, source_id=source_id, stage="queue", exc=exc)
            session.commit()
            reporter.fail(_format_error_summary(exc), message=f"「{existing.filename}」入库失败")
            raise


@shared_task(bind=True, max_retries=1)
def reindex_kb_task(
    self: Any,
    knowledge_base_id: str,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Celery 异步任务：原子重建知识库隔离向量索引（active_generation + 1）。"""
    del self
    settings = get_settings()
    reporter: JobProgressReporter | None = None
    with get_session_factory()() as session:
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            if job_id:
                JobProgressReporter(job_id).fail("知识库不存在", message="知识库不存在")
            return {"knowledge_base_id": knowledge_base_id, "status": "missing"}
        active_job_id = job_id
        if not active_job_id:
            created = create_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                job_type="vector_reindex",
                stage="queued",
                message="准备原子重建向量索引…",
            )
            session.commit()
            active_job_id = created.id
        reporter = JobProgressReporter(active_job_id)
        try:
            reporter.start(stage="embedding", message="正在扫描已就绪子块并重建向量索引…")

            def _on_reindex_progress(vec_stage: str, done: int, total: int) -> None:
                frac = (done / total) if total > 0 else 1.0
                pct = (frac * 85.0) if vec_stage == "embedding" else (85.0 + frac * 13.0)
                msg = (
                    f"向量化重建：{done}/{total} 子块"
                    if vec_stage == "embedding"
                    else f"写入新代索引：{done}/{total} 子块"
                )
                reporter.update(
                    stage=vec_stage,
                    current=done,
                    total=total,
                    percent=pct,
                    message=msg,
                    eta_current=done,
                    eta_total=total,
                )

            res = reindex_knowledge_base(
                session,
                knowledge_base_id=knowledge_base_id,
                settings=settings,
                on_progress=_on_reindex_progress,
            )
            session.commit()
            reporter.complete(
                message=(
                    f"原子重建完成：v{res['generation']}（共 {res['indexed_count']} 条分块）"
                ),
                metrics=res,
                total=res["indexed_count"],
            )
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "ok",
                "job_id": active_job_id,
                **res,
            }
        except JobCancelledError:
            session.rollback()
            reporter.cancel(message="原子重建向量索引已安全取消（原索引未受影响）")
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "cancelled",
                "job_id": active_job_id,
            }
        except Exception as exc:
            session.rollback()
            reporter.fail(_format_error_summary(exc), message="原子重建向量索引失败")
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "failed",
                "error": _format_error_summary(exc),
            }


@shared_task(bind=True, max_retries=2)
def rebuild_kb_graph_task(
    self: Any,
    knowledge_base_id: str,
    job_id: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Celery 异步任务：重建整个知识库的实体关系图谱与证据关联表。"""
    del self
    settings = get_settings()
    reporter: JobProgressReporter | None = None
    with get_session_factory()() as session:
        if job_id and is_kb_job_terminal(session, job_id):
            logger.info(
                "任务已处于终态，跳过重复投递的 rebuild_kb_graph_task job=%s", job_id
            )
            return {
                "knowledge_base_id": knowledge_base_id,
                "job_id": job_id,
                "status": "skipped_terminal",
            }
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            if job_id:
                JobProgressReporter(job_id).fail("知识库不存在", message="知识库不存在")
            return {"knowledge_base_id": knowledge_base_id, "status": "missing"}
        active_job_id = job_id
        if not active_job_id:
            created = create_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                job_type="graph_rebuild",
                stage="queued",
                message="准备全量重建知识图谱…",
            )
            session.commit()
            active_job_id = created.id
        reporter = JobProgressReporter(active_job_id)

        if not has_graph_llm_configured(settings):
            reporter.fail("LLM 未配置，无法执行异步图谱重建", message="LLM 未配置")
            raise RuntimeError("LLM 未配置，无法执行异步图谱重建")

        invoke_fn, invoke_messages_fn = _make_graph_model_and_invoker(settings)
        cfg = kb.retrieval_config or {}
        ext_cfg = parse_extract_config(
            cfg,
            default_enabled=bool(getattr(settings, "kb_default_graph_enabled", False)),
            default_mode=str(
                getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE)
            ),
        )
        raw_types = cfg.get("entity_types")
        entity_types = raw_types if isinstance(raw_types, list) else None
        try:
            reporter.start(stage="graph_extract", message="正在统计文档切片并准备重建图谱…")

            def _on_graph_progress(payload: dict[str, object]) -> None:
                cur = int(payload.get("current") or 0)  # type: ignore[arg-type]
                tot = int(payload.get("total") or 0)  # type: ignore[arg-type]
                d_idx = int(payload.get("doc_index") or 0)  # type: ignore[arg-type]
                d_tot = int(payload.get("doc_total") or 0)  # type: ignore[arg-type]
                fname = str(payload.get("filename") or "")
                ents = int(payload.get("entities") or 0)  # type: ignore[arg-type]
                rels = int(payload.get("relations") or 0)  # type: ignore[arg-type]
                failed_c = int(payload.get("failed_chunks") or 0)  # type: ignore[arg-type]
                s_failed = int(payload.get("sources_failed") or 0)  # type: ignore[arg-type]
                if fname:
                    msg = (
                        f"图谱构建 ({d_idx}/{d_tot}) {fname}：{cur}/{tot} 块"
                        f"（{ents} 实体 / {rels} 关系）"
                    )
                else:
                    msg = f"即将开始构建图谱：共 {d_tot} 篇文档 / {tot} 目标切片"
                reporter.update(
                    stage="graph_extract",
                    current=cur,
                    total=tot,
                    message=msg,
                    metrics={
                        "doc_index": d_idx,
                        "doc_total": d_tot,
                        "filename": fname,
                        "entities": ents,
                        "relations": rels,
                        "failed_chunks": failed_c,
                        "sources_failed": s_failed,
                    },
                    force=(cur == 0),
                )

            with kb_graph_lock(session, knowledge_base_id):
                reporter.reset_timer()
                stats = rebuild_kb_graph(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    invoke_fn=invoke_fn,
                    invoke_messages_fn=invoke_messages_fn,
                    entity_types=entity_types,
                    chunk_ratio=_graph_chunk_ratio_for_kb(kb),
                    extraction_mode=ext_cfg.extraction_mode,
                    extraction_unit=str(
                        getattr(
                            settings,
                            "graph_extraction_unit",
                            DEFAULT_GRAPH_EXTRACTION_UNIT,
                        )
                    ),
                    concurrency=int(
                        getattr(
                            settings,
                            "graph_extraction_concurrency",
                            DEFAULT_GRAPH_EXTRACTION_CONCURRENCY,
                        )
                    ),
                    extract_config=ext_cfg,
                    graph_store=get_graph_store(session, settings),
                    on_progress=_on_graph_progress,
                    resume=resume,
                    check_cancel_fn=reporter.check_cancelled,
                    checkpoint_dir=(
                        Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
                        / "_graph_checkpoints"
                    ),
                )
            session.commit()
            partial = bool(stats.get("sources_failed", 0) > 0 or stats.get("chunks_failed", 0) > 0)
            skipped_cnt = stats.get("chunks_failed", 0)
            skipped_suffix = f"（跳过 {skipped_cnt} 块）" if skipped_cnt else ""
            reporter.complete(
                message=(
                    f"图谱重建完成：{stats['sources_processed']} 篇文档，"
                    f"{stats['entities']} 实体 / {stats['relations']} 关系{skipped_suffix}"
                ),
                metrics=stats,
                partial=partial,
            )
            return {"knowledge_base_id": knowledge_base_id, "job_id": active_job_id, **stats}
        except JobCancelledError:
            reporter.cancel(message="全量图谱重建已安全取消")
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "cancelled",
                "job_id": active_job_id,
            }
        except Exception as exc:
            session.rollback()
            reporter.fail(_format_error_summary(exc), message="全量图谱重建失败")
            raise


@shared_task(bind=True, max_retries=2)
def rebuild_source_graph_task(
    self: Any,
    knowledge_base_id: str,
    source_id: str,
    job_id: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Celery 异步任务：仅重建指定来源文档的知识图谱（不清空同库其他已完成文档）。"""
    del self
    settings = get_settings()
    reporter: JobProgressReporter | None = None
    with get_session_factory()() as session:
        if job_id and is_kb_job_terminal(session, job_id):
            logger.info(
                "任务已处于终态，跳过重复投递的 rebuild_source_graph_task job=%s",
                job_id,
            )
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "job_id": job_id,
                "status": "skipped_terminal",
            }
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            if job_id:
                JobProgressReporter(job_id).fail("知识库不存在", message="知识库不存在")
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "status": "missing",
            }
        source = session.get(KnowledgeSource, source_id)
        if (
            source is None
            or source.knowledge_base_id != knowledge_base_id
            or source.status == "deleted"
        ):
            if job_id:
                JobProgressReporter(job_id).fail("来源文档不存在或已删除", message="来源不存在")
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "status": "missing",
            }

        filename = source.filename
        active_job_id = job_id
        if not active_job_id:
            created = create_kb_job(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                job_type="graph_source",
                stage="queued",
                message=f"准备构建图谱：{filename}",
                metrics={"filename": filename},
            )
            session.commit()
            active_job_id = created.id
        reporter = JobProgressReporter(active_job_id)

        if not has_graph_llm_configured(settings):
            reporter.fail("LLM 未配置，无法执行异步图谱重建", message="LLM 未配置")
            raise RuntimeError("LLM 未配置，无法执行异步图谱重建")

        try:
            reporter.start(
                stage="graph_extract",
                message=f"等待图谱写锁：{filename}",
                metrics={"filename": filename},
            )
            with kb_graph_lock(session, knowledge_base_id):
                reporter.reset_timer()
                source = session.get(KnowledgeSource, source_id)
                if source is None or source.status == "deleted":
                    reporter.fail("来源文档已删除", message="来源已删除")
                    return {
                        "knowledge_base_id": knowledge_base_id,
                        "source_id": source_id,
                        "status": "missing",
                    }
                source.graph_status = "building"
                source.graph_error = None
                session.commit()

                invoke_fn, invoke_messages_fn = _make_graph_model_and_invoker(settings)
                cfg = kb.retrieval_config or {}
                ext_cfg = parse_extract_config(
                    cfg,
                    default_enabled=bool(getattr(settings, "kb_default_graph_enabled", False)),
                    default_mode=str(
                        getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE)
                    ),
                )
                raw_types = cfg.get("entity_types")
                entity_types = raw_types if isinstance(raw_types, list) else None

                def _on_src_progress(
                    done: int,
                    target: int,
                    failed: int,
                    ents: int,
                    rels: int,
                ) -> None:
                    reporter.update(
                        stage="graph_extract",
                        current=done,
                        total=target,
                        message=(
                            f"图谱构建 {filename}：{done}/{target} 块"
                            f"（{ents} 实体 / {rels} 关系）"
                        ),
                        metrics={
                            "filename": filename,
                            "entities": ents,
                            "relations": rels,
                            "failed_chunks": failed,
                        },
                        force=(done == 0),
                    )

                stats = extract_source_graph(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=source_id,
                    invoke_fn=invoke_fn,
                    invoke_messages_fn=invoke_messages_fn,
                    entity_types=entity_types,
                    chunk_ratio=_graph_chunk_ratio_for_kb(kb),
                    extraction_mode=ext_cfg.extraction_mode,
                    extraction_unit=str(
                        getattr(
                            settings,
                            "graph_extraction_unit",
                            DEFAULT_GRAPH_EXTRACTION_UNIT,
                        )
                    ),
                    concurrency=int(
                        getattr(
                            settings,
                            "graph_extraction_concurrency",
                            DEFAULT_GRAPH_EXTRACTION_CONCURRENCY,
                        )
                    ),
                    extract_config=ext_cfg,
                    graph_store=get_graph_store(session, settings),
                    on_progress=_on_src_progress,
                    check_cancel_fn=reporter.check_cancelled,
                    resume=resume,
                    checkpoint_dir=(
                        Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
                        / "_graph_checkpoints"
                    ),
                )
                source.graph_status = "ready"
                source.graph_error = None
                session.commit()
                partial = stats.get("chunks_failed", 0) > 0
                reporter.complete(
                    message=(
                        f"「{filename}」图谱完成：{stats['entities_extracted']} 实体 / "
                        f"{stats['relations_extracted']} 关系"
                        + (f"（跳过 {stats['chunks_failed']} 块）" if partial else "")
                    ),
                    metrics={
                        "filename": filename,
                        "entities": stats["entities_extracted"],
                        "relations": stats["relations_extracted"],
                        "failed_chunks": stats["chunks_failed"],
                    },
                    partial=partial,
                    total=stats["target_chunks"],
                )
                return {
                    "knowledge_base_id": knowledge_base_id,
                    "source_id": source_id,
                    "graph_status": "ready",
                    "job_id": active_job_id,
                    **stats,
                }
        except JobCancelledError:
            session.rollback()
            refreshed = session.get(KnowledgeSource, source_id)
            if refreshed is not None and refreshed.status != "deleted":
                refreshed.graph_status = "failed"
                refreshed.graph_error = "图谱构建已取消"
                session.commit()
            reporter.cancel(message=f"「{filename}」图谱构建已安全取消")
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "graph_status": "failed",
                "status": "cancelled",
                "job_id": active_job_id,
            }
        except Exception as exc:
            logger.warning(
                "单来源图谱重建失败 kb=%s source=%s：%s",
                knowledge_base_id,
                source_id,
                exc,
            )
            session.rollback()
            refreshed = session.get(KnowledgeSource, source_id)
            if refreshed is not None and refreshed.status != "deleted":
                refreshed.graph_status = "failed"
                refreshed.graph_error = _format_error_summary(exc)
                session.commit()
            reporter.fail(_format_error_summary(exc), message=f"「{filename}」图谱构建失败")
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "graph_status": "failed",
                "error": _format_error_summary(exc),
            }
