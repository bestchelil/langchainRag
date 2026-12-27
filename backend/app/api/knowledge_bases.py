"""隔离知识库管理、统一入库与向量检索接口。"""

import shutil
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, inspect, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.config import UPLOAD_ENVELOPE_SLACK_BYTES, Settings, get_settings
from backend.app.security import require_kb_role, require_role
from backend.app.services.ingestion.pipeline import build_parser_config, stage_kb_source
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.app.services.jobs import (
    JobProgressReporter,
    attach_celery_task_id,
    create_kb_job,
    find_active_kb_job,
    serialize_kb_job,
)
from backend.app.services.kb_pipeline import (
    PipelineStageError,
    SourceBusyError,
    SourceDeletionError,
    delete_kb_source,
    mark_source_failed,
    process_kb_source_task,
    reindex_kb_task,
    reindex_knowledge_base,
    run_kb_source_pipeline,
)
from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)
from backend.app.services.knowledge_vector import KnowledgeVectorError
from backend.app.services.retrieval import (
    HybridGraphRetriever,
    KnowledgeRetriever,
    RetrievalOptions,
)
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.docparser import (
    SUPPORTED_EXTENSIONS,
    DocParserError,
    DocumentTooLargeError,
    InvalidDocumentError,
    RemoteParserError,
    UnsupportedFormatError,
    list_engines,
)

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


class ParserEngineRulePayload(BaseModel):
    file_types: list[str] = Field(min_length=1, max_length=32)
    engine: str = Field(min_length=1, max_length=32)


class ChunkConfigPayload(BaseModel):
    parent_chunk_size: int | None = Field(default=None, ge=200, le=8000)
    parent_chunk_overlap: int | None = Field(default=None, ge=0, le=2000)
    child_chunk_size: int | None = Field(default=None, ge=50, le=2000)
    child_chunk_overlap: int | None = Field(default=None, ge=0, le=500)
    parser_engine_rules: list[ParserEngineRulePayload] | None = None

    @model_validator(mode="after")
    def _validate_relations(self) -> "ChunkConfigPayload":
        if (
            self.parent_chunk_size is not None
            and self.child_chunk_size is not None
            and self.child_chunk_size > self.parent_chunk_size
        ):
            raise ValueError("child_chunk_size 不能大于 parent_chunk_size")
        if (
            self.parent_chunk_size is not None
            and self.parent_chunk_overlap is not None
            and self.parent_chunk_overlap >= self.parent_chunk_size
        ):
            raise ValueError("parent_chunk_overlap 必须小于 parent_chunk_size")
        if (
            self.child_chunk_size is not None
            and self.child_chunk_overlap is not None
            and self.child_chunk_overlap >= self.child_chunk_size
        ):
            raise ValueError("child_chunk_overlap 必须小于 child_chunk_size")
        return self


class CreateKnowledgeBase(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class UpdateKnowledgeBase(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    chunk_config: ChunkConfigPayload | None = None
    retrieval_config: dict[str, Any] | None = None


class UpsertMemberRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)
    role: KbRole = KbRole.viewer


@router.post("", status_code=201)
def create_knowledge_base(
    payload: CreateKnowledgeBase,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="知识库名称不能为空")
    kb = KnowledgeBase(
        name=name,
        description=payload.description,
        created_by=user.id,
        tenant_id=user.tenant_id,
    )
    session.add(kb)
    session.flush()
    session.add(
        KnowledgeBaseMember(
            knowledge_base_id=kb.id,
            user_id=user.id,
            role=KbRole.owner,
        )
    )
    session.commit()
    session.refresh(kb)
    return {"id": kb.id, "name": kb.name}


@router.get("")
def list_knowledge_bases(
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    if user.role == Role.admin:
        stmt = select(KnowledgeBase)
        if user.tenant_id is not None:
            stmt = stmt.where(KnowledgeBase.tenant_id == user.tenant_id)
        rows = session.scalars(stmt.order_by(KnowledgeBase.created_at.desc())).all()
    else:
        stmt = (
            select(KnowledgeBase)
            .join(KnowledgeBaseMember, KnowledgeBaseMember.knowledge_base_id == KnowledgeBase.id)
            .where(KnowledgeBaseMember.user_id == user.id)
        )
        if user.tenant_id is not None:
            stmt = stmt.where(KnowledgeBase.tenant_id == user.tenant_id)
        rows = session.scalars(stmt.order_by(KnowledgeBase.created_at.desc())).all()
    return [{"id": row.id, "name": row.name} for row in rows]


@router.get("/parser-engines")
def list_parser_engines(
    _: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
    settings: Settings = Depends(get_settings),
):
    """列出可用文档解析引擎及其状态（对齐 WeKnora ListAllEngines）。"""
    cfg = build_parser_config(settings)
    return [info.to_dict() for info in list_engines(cfg)]


@router.get("/upload-limits")
def get_upload_limits(
    _: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
    settings: Settings = Depends(get_settings),
):
    """返回后端统一生效的文件上传大小上限（对齐 WeKnora 单一事实源 MAX_FILE_SIZE_MB）。"""
    max_bytes = int(getattr(settings, "kb_max_upload_bytes", 50 * 1024 * 1024))
    max_mb = max(1, (max_bytes + 1024 * 1024 - 1) // (1024 * 1024))
    return {
        "max_upload_size_mb": max_mb,
        "max_upload_size_bytes": max_bytes,
        "envelope_slack_bytes": UPLOAD_ENVELOPE_SLACK_BYTES,
    }


@router.get("/{knowledge_base_id}")
def get_knowledge_base_detail(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    source_count = session.scalar(
        select(func.count(KnowledgeSource.id)).where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
        )
    ) or 0
    return {
        "id": kb.id,
        "name": kb.name,
        "description": kb.description,
        "embedding_model_id": kb.embedding_model_id,
        "active_generation": kb.active_generation,
        "chunk_config": kb.chunk_config,
        "retrieval_config": kb.retrieval_config,
        "created_by": kb.created_by,
        "created_at": kb.created_at.isoformat() if kb.created_at else None,
        "source_count": int(source_count),
    }


@router.patch("/{knowledge_base_id}")
def update_knowledge_base(
    knowledge_base_id: str,
    payload: UpdateKnowledgeBase,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if payload.name is not None:
        cleaned = payload.name.strip()
        if not cleaned:
            raise HTTPException(status_code=422, detail="知识库名称不能为空")
        kb.name = cleaned
    if payload.description is not None:
        kb.description = payload.description
    if payload.chunk_config is not None:
        chunk_updates = payload.chunk_config.model_dump(exclude_none=True)
        merged_cfg = {**(kb.chunk_config or {}), **chunk_updates}
        p_size = int(merged_cfg.get("parent_chunk_size", 1200))
        p_ov = int(merged_cfg.get("parent_chunk_overlap", 0))
        c_size = int(merged_cfg.get("child_chunk_size", 250))
        c_ov = int(merged_cfg.get("child_chunk_overlap", 50))
        if c_size > p_size or p_ov >= p_size or c_ov >= c_size:
            raise HTTPException(status_code=422, detail="chunk_config 分块大小与重叠参数冲突")
        kb.chunk_config = chunk_updates
    if payload.retrieval_config is not None:
        # 局部合并 retrieval_config，避免覆盖已有的 graph_enabled / entity_types 等图谱配置。
        kb.retrieval_config = {**(kb.retrieval_config or {}), **payload.retrieval_config}
    session.commit()
    session.refresh(kb)
    return {
        "id": kb.id,
        "name": kb.name,
        "description": kb.description,
        "embedding_model_id": kb.embedding_model_id,
        "active_generation": kb.active_generation,
        "chunk_config": kb.chunk_config,
        "retrieval_config": kb.retrieval_config,
        "created_by": kb.created_by,
        "created_at": kb.created_at.isoformat() if kb.created_at else None,
    }


@router.delete("/{knowledge_base_id}", status_code=204)
def delete_knowledge_base(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner)),
    settings=Depends(get_settings),
):
    from backend.app.services.wiki import WikiBusyError, wiki_kb_lock

    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    source_ids = list(
        session.scalars(
            select(KnowledgeSource.id).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id
            )
        ).all()
    )
    try:
        with wiki_kb_lock(session, knowledge_base_id):
            for sid in source_ids:
                delete_kb_source(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=sid,
                    settings=settings,
                )
            # 显式清理关联子表（兼容未启用 FK CASCADE 的 SQLite）。
            from backend.db.connector_models import ConnectorSyncJob, DataSourceConnector
            from backend.db.graph_models import (
                KgEntity,
                KgEntityEvidence,
                KgRelation,
                KgRelationEvidence,
            )
            from backend.db.integration_models import ImChannel, ImChannelSessionMap
            from backend.db.wiki_models import (
                WikiFolder,
                WikiPage,
                WikiPageEvidence,
                WikiPageRevision,
            )

            # 使用 session 当前连接做表探测，避免 Engine 级 inspect 在 StaticPool 下触发隐式回滚
            existing_tables = set(inspect(session.connection()).get_table_names())
            if ConnectorSyncJob.__tablename__ in existing_tables:
                session.execute(
                    delete(ConnectorSyncJob).where(
                        ConnectorSyncJob.knowledge_base_id == knowledge_base_id
                    )
                )
            if DataSourceConnector.__tablename__ in existing_tables:
                session.execute(
                    delete(DataSourceConnector).where(
                        DataSourceConnector.knowledge_base_id == knowledge_base_id
                    )
                )
            if (
                ImChannelSessionMap.__tablename__ in existing_tables
                and ImChannel.__tablename__ in existing_tables
            ):
                ch_ids = list(
                    session.scalars(
                        select(ImChannel.id).where(
                            ImChannel.knowledge_base_id == knowledge_base_id
                        )
                    ).all()
                )
                if ch_ids:
                    session.execute(
                        delete(ImChannelSessionMap).where(
                            ImChannelSessionMap.channel_id.in_(ch_ids)
                        )
                    )
            if ImChannel.__tablename__ in existing_tables:
                session.execute(
                    delete(ImChannel).where(ImChannel.knowledge_base_id == knowledge_base_id)
                )
            if WikiPageEvidence.__tablename__ in existing_tables:
                session.execute(
                    delete(WikiPageEvidence).where(
                        WikiPageEvidence.knowledge_base_id == knowledge_base_id
                    )
                )
            if WikiPageRevision.__tablename__ in existing_tables:
                session.execute(
                    delete(WikiPageRevision).where(
                        WikiPageRevision.knowledge_base_id == knowledge_base_id
                    )
                )
            if WikiPage.__tablename__ in existing_tables:
                session.execute(
                    delete(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
                )
            if WikiFolder.__tablename__ in existing_tables:
                session.execute(
                    delete(WikiFolder).where(WikiFolder.knowledge_base_id == knowledge_base_id)
                )
            if KgRelationEvidence.__tablename__ in existing_tables:
                session.execute(
                    delete(KgRelationEvidence).where(
                        KgRelationEvidence.knowledge_base_id == knowledge_base_id
                    )
                )
            if KgEntityEvidence.__tablename__ in existing_tables:
                session.execute(
                    delete(KgEntityEvidence).where(
                        KgEntityEvidence.knowledge_base_id == knowledge_base_id
                    )
                )
            if KgRelation.__tablename__ in existing_tables:
                session.execute(
                    delete(KgRelation).where(KgRelation.knowledge_base_id == knowledge_base_id)
                )
            if KgEntity.__tablename__ in existing_tables:
                session.execute(
                    delete(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
                )
            if KnowledgeBaseMember.__tablename__ in existing_tables:
                session.execute(
                    delete(KnowledgeBaseMember).where(
                        KnowledgeBaseMember.knowledge_base_id == knowledge_base_id
                    )
                )
            session.delete(kb)
            session.commit()
    except (SourceBusyError, WikiBusyError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except SourceDeletionError as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from None
    asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets"))).resolve()
    kb_dir = (asset_root / knowledge_base_id).resolve()
    if asset_root in kb_dir.parents and kb_dir.is_dir():
        shutil.rmtree(kb_dir, ignore_errors=True)


@router.get("/{knowledge_base_id}/members")
def list_kb_members(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    rows = session.execute(
        select(KnowledgeBaseMember, User.username, User.role)
        .outerjoin(User, User.id == KnowledgeBaseMember.user_id)
        .where(KnowledgeBaseMember.knowledge_base_id == knowledge_base_id)
        .order_by(KnowledgeBaseMember.created_at.asc())
    ).all()
    return [
        {
            "user_id": member.user_id,
            "username": username or member.user_id,
            "role": member.role.value,
            "system_role": sys_role.value if sys_role else None,
        }
        for member, username, sys_role in rows
    ]


@router.post("/{knowledge_base_id}/members", status_code=201)
def upsert_kb_member(
    knowledge_base_id: str,
    payload: UpsertMemberRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner)),
):
    existing = session.scalar(
        select(KnowledgeBaseMember).where(
            KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
            KnowledgeBaseMember.user_id == payload.user_id,
        )
    )
    if existing is not None:
        existing.role = payload.role
        session.commit()
        return {
            "knowledge_base_id": knowledge_base_id,
            "user_id": payload.user_id,
            "role": existing.role.value,
        }
    member = KnowledgeBaseMember(
        knowledge_base_id=knowledge_base_id,
        user_id=payload.user_id,
        role=payload.role,
    )
    session.add(member)
    session.commit()
    return {
        "knowledge_base_id": knowledge_base_id,
        "user_id": payload.user_id,
        "role": member.role.value,
    }


@router.delete("/{knowledge_base_id}/members/{user_id}", status_code=204)
def remove_kb_member(
    knowledge_base_id: str,
    user_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner)),
):
    member = session.scalar(
        select(KnowledgeBaseMember).where(
            KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
            KnowledgeBaseMember.user_id == user_id,
        )
    )
    if member is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    session.delete(member)
    session.commit()


def build_kb_search_retriever(
    session: Session, settings: Settings, *, include_graph: bool = False
) -> KnowledgeRetriever:
    """构造单库/多库检索编排器，便于 API 与测试统一替换依赖。"""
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
    if include_graph:
        return HybridGraphRetriever(
            session=session,
            embeddings=embeddings,
            vector_store=backend,
            settings=settings,
        )
    return KnowledgeRetriever(
        session=session,
        embeddings=embeddings,
        vector_store=backend,
        settings=settings,
    )


@router.get("/{knowledge_base_id}/search")
def search_vector(
    knowledge_base_id: str,
    q: str = Query(min_length=1, max_length=200),
    top_k: int = Query(default=5, ge=1, le=20),
    expand_parents: bool = Query(default=False),
    mode: Literal["hybrid", "dense", "sparse"] = Query(default="hybrid"),
    include_graph: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    """隔离混合检索接口：默认执行 Dense + BM25 + RRF + Rerank，可选 Graph 联合召回与展开父块。"""
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="查询内容不能为空")
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not settings.embedding_base_url or not settings.embedding_api_key:
        raise HTTPException(status_code=503, detail="隔离 embedding 服务未配置")
    if not settings.isolated_milvus_uri or not settings.isolated_milvus_collection:
        raise HTTPException(status_code=503, detail="隔离向量库未配置")
    try:
        retriever = (
            build_kb_search_retriever(session, settings, include_graph=True)
            if include_graph
            else build_kb_search_retriever(session, settings)
        )
        bundle = retriever.retrieve(
            query=query,
            knowledge_base_ids=[knowledge_base_id],
            options=RetrievalOptions(
                top_k=top_k,
                mode=mode,
                expand_parents=expand_parents,
                graph_enabled=True if include_graph else None,
            ),
        )
    except (KnowledgeEmbeddingError, KnowledgeVectorError, IsolatedMilvusError):
        raise HTTPException(status_code=502, detail="隔离检索失败") from None

    parent_by_id = {
        blk.parent_id: blk.content
        for blk in bundle.context_blocks
        if blk.parent_id
    }
    out: list[dict[str, Any]] = []
    for ev in bundle.evidence_chunks:
        item: dict[str, Any] = {
            "chunk_id": ev.chunk_id,
            "source_id": ev.source_id,
            "knowledge_base_id": ev.knowledge_base_id,
            "filename": ev.filename,
            "sequence": ev.sequence,
            "score": round(ev.score, 6),
            "dense_score": round(ev.dense_score, 6) if ev.dense_score is not None else None,
            "sparse_score": round(ev.sparse_score, 6) if ev.sparse_score is not None else None,
            "rrf_score": round(ev.rrf_score, 6) if ev.rrf_score is not None else None,
            "rerank_score": round(ev.rerank_score, 6) if ev.rerank_score is not None else None,
            "content": ev.content,
            "page": ev.page,
            "locators": ev.locators,
        }
        if ev.retrieval_channels:
            item["retrieval_channels"] = ev.retrieval_channels
        if ev.graph_score is not None:
            item["graph_score"] = round(ev.graph_score, 6)
        if expand_parents:
            item["parent_id"] = ev.parent_id
            parent_text = parent_by_id.get(ev.parent_id) if ev.parent_id else None
            if parent_text is not None:
                item["parent_content"] = parent_text
        out.append(item)
    return out


@router.get("/{knowledge_base_id}/search-literal")
def search_literal(
    knowledge_base_id: str,
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    """字面子串调试检索；不调用 BM25、向量、重排或大模型。"""
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="查询内容不能为空")
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource.filename)
        .join(
            KnowledgeSource,
            KnowledgeChunk.source_id == KnowledgeSource.id,
        )
        .where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
            KnowledgeChunk.content.contains(query, autoescape=True),
        )
        .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        .limit(limit)
    ).all()
    return [
        {
            "chunk_id": chunk.id,
            "source_id": chunk.source_id,
            "filename": filename,
            "sequence": chunk.sequence,
            "content": chunk.content,
        }
        for chunk, filename in rows
    ]


def _count_source_assets(asset_root: Path, knowledge_base_id: str, source: KnowledgeSource) -> int:
    img_dir = (asset_root / knowledge_base_id / source.id).resolve()
    if not img_dir.is_dir():
        return 0
    return sum(1 for p in img_dir.iterdir() if p.is_file() and p.name != source.raw_asset_name)


def _serialize_source_meta(source: KnowledgeSource) -> dict[str, Any]:
    return {
        "id": source.id,
        "filename": source.filename,
        "source_type": source.source_type,
        "status": source.status,
        "failed_stage": source.failed_stage,
        "error_message": source.error_message,
        "graph_status": source.graph_status,
        "graph_error": source.graph_error,
        "parent_count": int(source.parent_count or 0),
        "child_count": int(source.child_count or 0),
        "indexed_chunk_count": int(source.indexed_chunk_count or 0),
        "parser_engine": source.parser_engine,
        "created_at": source.created_at.isoformat() if source.created_at else None,
    }


def _http_error_for_pipeline_cause(cause: Exception) -> HTTPException:
    if isinstance(cause, (UnsupportedFormatError, InvalidDocumentError)):
        return HTTPException(status_code=400, detail=str(cause))
    if isinstance(cause, DocumentTooLargeError):
        return HTTPException(status_code=413, detail=str(cause))
    if isinstance(cause, ValueError):
        return HTTPException(status_code=400, detail=str(cause))
    if isinstance(
        cause,
        (
            RemoteParserError,
            DocParserError,
            KnowledgeEmbeddingError,
            KnowledgeVectorError,
            IsolatedMilvusError,
        ),
    ):
        return HTTPException(status_code=502, detail="文档解析或向量索引失败")
    return HTTPException(status_code=500, detail="文档入库处理失败")


def _enqueue_kb_source_task(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    filename: str,
    engine: str | None,
    created_by: str | None = None,
) -> str:
    active = find_active_kb_job(
        session,
        knowledge_base_id=knowledge_base_id,
        job_type="ingest",
        source_id=source_id,
    )
    job = active or create_kb_job(
        session,
        knowledge_base_id=knowledge_base_id,
        source_id=source_id,
        job_type="ingest",
        stage="queued",
        message=f"已加入入库队列：{filename}",
        metrics={"filename": filename},
        created_by=created_by,
    )
    session.commit()
    try:
        task = process_kb_source_task.delay(knowledge_base_id, source_id, engine, job.id)
        attach_celery_task_id(session, job.id, getattr(task, "id", None))
        return job.id
    except Exception as exc:
        mark_source_failed(session, source_id=source_id, stage="queue", exc=exc)
        session.commit()
        JobProgressReporter(job.id).fail(str(exc), message="异步入库队列不可用")
        raise HTTPException(status_code=503, detail="异步入库队列不可用，请稍后重试") from None


@router.post("/{knowledge_base_id}/sources/upload", status_code=201)
async def upload_unified_source(
    knowledge_base_id: str,
    file: UploadFile = File(...),
    engine: str | None = Query(default=None),
    async_process: bool = Query(default=False),
    force_reparse: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings=Depends(get_settings),
):
    """统一多格式上传：暂存原始文件，随后同步或异步执行解析、切分与索引。"""
    raw_name = (file.filename or "").strip()
    if not raw_name or len(raw_name) > 255 or "/" in raw_name or "\\" in raw_name:
        await file.close()
        raise HTTPException(status_code=400, detail="无效的文件名")
    ext = Path(raw_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        await file.close()
        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {ext or '<none>'}")
    max_bytes = int(getattr(settings, "kb_max_upload_bytes", 50 * 1024 * 1024))
    max_mb = max(1, (max_bytes + 1024 * 1024 - 1) // (1024 * 1024))
    try:
        data = await file.read(max_bytes + 1)
        if not data:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(data) > max_bytes:
            raise HTTPException(status_code=413, detail=f"文件大小不能超过 {max_mb} MiB")
        asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))

        def _stage_and_process() -> dict[str, Any]:
            src, should_process = stage_kb_source(
                session,
                knowledge_base_id=knowledge_base_id,
                filename=raw_name,
                content=data,
                settings=settings,
                asset_root=asset_root,
                force_reparse=force_reparse,
            )
            if not should_process:
                session.commit()
                return {
                    "id": src.id,
                    "filename": src.filename,
                    "status": src.status,
                    "failed_stage": src.failed_stage,
                    "parent_count": int(src.parent_count or 0),
                    "child_count": int(src.child_count or 0),
                    "image_count": _count_source_assets(asset_root, knowledge_base_id, src),
                    "indexed_count": int(src.indexed_chunk_count or 0),
                    "parser_engine": src.parser_engine,
                }

            if async_process:
                session.commit()
                job_id = _enqueue_kb_source_task(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=src.id,
                    filename=src.filename,
                    engine=engine,
                    created_by=user.id,
                )
                return {
                    "id": src.id,
                    "filename": src.filename,
                    "status": src.status,
                    "failed_stage": src.failed_stage,
                    "parent_count": int(src.parent_count or 0),
                    "child_count": int(src.child_count or 0),
                    "image_count": 0,
                    "indexed_count": int(src.indexed_chunk_count or 0),
                    "parser_engine": src.parser_engine,
                    "job_id": job_id,
                }

            session.commit()
            try:
                res = run_kb_source_pipeline(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=src.id,
                    settings=settings,
                    engine=engine,
                    force_reparse=force_reparse,
                )
                session.commit()
            except PipelineStageError as wrapper:
                session.rollback()
                mark_source_failed(
                    session, source_id=src.id, stage=wrapper.stage, exc=wrapper.cause
                )
                session.commit()
                raise _http_error_for_pipeline_cause(wrapper.cause) from None

            session.refresh(src)
            return {
                "id": src.id,
                "filename": src.filename,
                "status": res["status"],
                "failed_stage": None,
                "parent_count": int(res.get("parent_count", 0)),
                "child_count": int(res.get("child_count", 0)),
                "image_count": _count_source_assets(asset_root, knowledge_base_id, src),
                "indexed_count": int(res.get("indexed_count", 0)),
                "parser_engine": res.get("parser_engine"),
            }

        # 将同步 DB/解析/向量化逻辑放到线程池执行，避免阻塞 uvicorn 事件循环导致刷新与健康检查卡死
        return await run_in_threadpool(_stage_and_process)
    except HTTPException:
        raise
    except (UnsupportedFormatError, InvalidDocumentError) as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except DocumentTooLargeError as exc:
        session.rollback()
        raise HTTPException(status_code=413, detail=str(exc)) from None
    except (SourceBusyError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    finally:
        await file.close()


@router.get("/{knowledge_base_id}/assets/{source_id}/{filename}")
def get_source_asset(
    knowledge_base_id: str,
    source_id: str,
    filename: str,
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings=Depends(get_settings),
):
    """按知识库成员权限提供已存文档资产，防止路径穿越。"""
    if "/" in filename or "\\" in filename or filename in {"", ".", ".."}:
        raise HTTPException(status_code=400, detail="无效资产文件名")
    src = session.scalar(
        select(KnowledgeSource.id).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if src is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
    source_dir = (asset_root / knowledge_base_id / source_id).resolve()
    target = (source_dir / filename).resolve()
    if source_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="资产文件不存在")
    return FileResponse(target, headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/{knowledge_base_id}/sources/{source_id}")
def delete_source_endpoint(
    knowledge_base_id: str,
    source_id: str,
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings=Depends(get_settings),
):
    """删除来源文档、切片、本地资产以及隔离 Milvus 向量。"""
    try:
        deleted = delete_kb_source(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            settings=settings,
        )
    except SourceBusyError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except SourceDeletionError as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not deleted:
        raise HTTPException(status_code=404, detail="来源不存在")
    session.commit()
    return {"deleted": True, "source_id": source_id}


@router.post("/{knowledge_base_id}/reindex")
def reindex_kb_endpoint(
    knowledge_base_id: str,
    async_process: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings=Depends(get_settings),
):
    """在 active_generation + 1 下重建隔离 Milvus 集合并清理旧代数。"""
    if async_process:
        if session.get(KnowledgeBase, knowledge_base_id) is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        if not (
            str(getattr(settings, "embedding_base_url", "") or "").strip()
            and str(getattr(settings, "embedding_api_key", "") or "").strip()
            and str(getattr(settings, "isolated_milvus_uri", "") or "").strip()
            and str(getattr(settings, "isolated_milvus_collection", "") or "").strip()
        ):
            raise HTTPException(
                status_code=503, detail="isolated embedding or milvus is not configured"
            )
        active = find_active_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="vector_reindex",
        )
        if active is not None:
            return {
                "status": "running",
                "already_running": True,
                "task_id": active.celery_task_id,
                "job_id": active.id,
                "job": serialize_kb_job(active),
            }
        job = create_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="vector_reindex",
            stage="queued",
            message="已加入原子重建向量索引队列…",
            created_by=user.id,
        )
        session.commit()
        try:
            task = reindex_kb_task.delay(knowledge_base_id, job.id)
        except Exception as exc:
            JobProgressReporter(job.id).fail(str(exc), message="异步任务队列不可用")
            raise HTTPException(status_code=503, detail="异步任务队列不可用") from None
        task_id = getattr(task, "id", None)
        attach_celery_task_id(session, job.id, task_id)
        session.refresh(job)
        return {
            "status": "queued",
            "task_id": task_id,
            "job_id": job.id,
            "job": serialize_kb_job(job),
        }

    try:
        res = reindex_knowledge_base(
            session, knowledge_base_id=knowledge_base_id, settings=settings
        )
        session.commit()
        return res
    except LookupError:
        session.rollback()
        raise HTTPException(status_code=404, detail="知识库不存在") from None
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except (KnowledgeEmbeddingError, KnowledgeVectorError, IsolatedMilvusError):
        session.rollback()
        raise HTTPException(status_code=502, detail="重建索引失败") from None


@router.get("/{knowledge_base_id}/sources")
def list_sources(
    knowledge_base_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    include_meta: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    rows = session.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
        )
        .order_by(KnowledgeSource.id)
        .offset(offset)
        .limit(limit)
    ).all()
    # 绝不对外暴露内部产物路径、文件系统路径或源文件哈希。
    if not include_meta:
        return [{"id": row.id, "filename": row.filename} for row in rows]
    return [_serialize_source_meta(row) for row in rows]


@router.get("/{knowledge_base_id}/sources/{source_id}")
def get_source_detail(
    knowledge_base_id: str,
    source_id: str,
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    """查询单个来源的入库流水线状态及切片/向量计数。"""
    source = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    return _serialize_source_meta(source)


@router.post("/{knowledge_base_id}/sources/{source_id}/retry")
def retry_source_endpoint(
    knowledge_base_id: str,
    source_id: str,
    async_process: bool = Query(default=False),
    force_reparse: bool = Query(default=False),
    engine: str | None = Query(default=None),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings=Depends(get_settings),
):
    """重试失败的来源（如可复用则从 chunked 阶段续跑）或强制重新解析。"""
    source = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status != "deleted",
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    if source.status in {"pending", "parsing", "indexing", "deleting"}:
        raise HTTPException(status_code=409, detail="文档正在处理中，请稍后再试")
    if source.status == "ready" and not force_reparse:
        return _serialize_source_meta(source)

    has_chunks = (
        session.scalar(
            select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id).limit(1)
        )
        is not None
    )
    can_resume_indexing = (
        not force_reparse
        and has_chunks
        and (source.status == "chunked" or source.failed_stage == "indexing")
    )
    if not can_resume_indexing:
        asset_root = Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
        raw_name = source.raw_asset_name or f"raw{Path(source.filename).suffix.lower()}"
        source_dir = (asset_root / knowledge_base_id / source.id).resolve()
        raw_path = (source_dir / raw_name).resolve()
        if raw_path.parent != source_dir or not raw_path.is_file():
            raise HTTPException(status_code=422, detail="原始源文件已丢失，请重新上传")

    if can_resume_indexing:
        source.status = "indexing" if async_process else "chunked"
    else:
        source.status = "pending"
    source.failed_stage = None
    source.error_message = None

    if async_process:
        session.commit()
        job_id = _enqueue_kb_source_task(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source.id,
            filename=source.filename,
            engine=engine,
            created_by=user.id,
        )
        session.refresh(source)
        return {**_serialize_source_meta(source), "job_id": job_id}

    session.commit()
    try:
        run_kb_source_pipeline(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source.id,
            settings=settings,
            engine=engine,
            force_reparse=force_reparse,
        )
        session.commit()
    except PipelineStageError as wrapper:
        session.rollback()
        mark_source_failed(session, source_id=source.id, stage=wrapper.stage, exc=wrapper.cause)
        session.commit()
        raise _http_error_for_pipeline_cause(wrapper.cause) from None
    except SourceBusyError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None

    session.refresh(source)
    return _serialize_source_meta(source)


@router.get("/{knowledge_base_id}/sources/{source_id}/chunks")
def list_chunks(
    knowledge_base_id: str,
    source_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    include_meta: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    source = session.scalar(
        select(KnowledgeSource.id).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    rows = session.scalars(
        select(KnowledgeChunk)
        .where(
            KnowledgeChunk.source_id == source_id,
        )
        .order_by(KnowledgeChunk.sequence)
        .offset(offset)
        .limit(limit)
    ).all()
    if not include_meta:
        return [
            {
                "id": row.id,
                "sequence": row.sequence,
                "content": row.content,
                "start_offset": row.start_offset,
                "end_offset": row.end_offset,
            }
            for row in rows
        ]
    return [
        {
            "id": row.id,
            "sequence": row.sequence,
            "content": row.content,
            "start_offset": row.start_offset,
            "end_offset": row.end_offset,
            "chunk_role": row.chunk_role,
            "parent_id": row.parent_id,
            "block_type": row.block_type,
            "page": row.page,
            "locators": row.locators,
        }
        for row in rows
    ]
