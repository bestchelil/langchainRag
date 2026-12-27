"""知识图谱接口：双后端概览、子图/详情、搜索、向导与重建。"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.graph_rag import (
    DEFAULT_GRAPH_CHUNK_RATIO,
    DEFAULT_GRAPH_EXTRACTION_CONCURRENCY,
    DEFAULT_GRAPH_EXTRACTION_MODE,
    DEFAULT_GRAPH_EXTRACTION_UNIT,
    ENTITY_TYPES,
    WEKNORA_FABRI_TEXT_NO_TAG,
    WEKNORA_FABRI_TEXT_WITH_TAG,
    WEKNORA_TAG_OPTIONS,
    build_graph_extraction_units,
    compute_chunk_target_count,
    extract_query_entities,
    extract_source_graph,
    extract_text_relations_preview,
    get_graph_backend_name,
    get_graph_store,
    get_kb_entity_detail,
    get_kb_graph_ego,
    get_kb_graph_overview,
    graph_search,
    parse_extract_config,
    preview_source_graph,
    rebuild_kb_graph,
)
from backend.app.services.jobs import (
    JobProgressReporter,
    attach_celery_task_id,
    create_kb_job,
    find_active_kb_job,
    serialize_kb_job,
)
from backend.app.services.kb_pipeline import (
    kb_graph_lock,
    rebuild_kb_graph_task,
    rebuild_source_graph_task,
)
from backend.app.services.model_factory import (
    build_task_chat_model,
    create_model,
    has_graph_llm_configured,
)
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}", tags=["graph"])


class GraphSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200)
    hops: int = Field(default=2, ge=0, le=3)
    max_nodes: int = Field(default=20, ge=1, le=200)
    max_relations: int = Field(default=50, ge=1, le=500)
    max_source_chunks: int = Field(default=20, ge=1, le=50)


class GraphConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph_enabled: bool
    extraction_mode: Literal["single_stage", "two_stage"] | None = None
    entity_types: list[str] = Field(default_factory=lambda: sorted(ENTITY_TYPES))
    graph_hops: int = Field(default=2, ge=1, le=3)
    graph_chunk_ratio: float = Field(default=DEFAULT_GRAPH_CHUNK_RATIO, ge=0.05, le=1.0)
    tags: list[str] | None = None
    text: str | None = Field(default=None, max_length=5000)
    nodes: list[dict[str, Any]] | None = None
    relations: list[dict[str, Any]] | None = None
    custom_instructions: str | None = Field(default=None, max_length=4000)


class GraphTestBuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str | None = None
    sample_chunks: int = Field(default=3, ge=1, le=10)
    entity_types: list[str] | None = None
    extraction_mode: Literal["single_stage", "two_stage"] | None = None


class GraphFabriTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tags: list[str] = Field(default_factory=list)


class GraphExtractTextRelationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=5000)
    tags: list[str] = Field(min_length=1)
    custom_instructions: str = Field(default="", max_length=4000)


class GraphRebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_model_costs: Literal[True]
    resume: bool = False

    @field_validator("confirm_model_costs", mode="before")
    @classmethod
    def _require_true(cls, value):
        if value is not True:
            raise ValueError("explicit consent required")
        return value


def _resolve_chunk_ratio(cfg: dict) -> float:
    raw = cfg.get("graph_chunk_ratio", DEFAULT_GRAPH_CHUNK_RATIO)
    try:
        return max(0.05, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_GRAPH_CHUNK_RATIO


def _resolve_graph_store(session: Session, settings: Settings):
    try:
        return get_graph_store(session, settings)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"图谱存储不可用: {exc}") from None


def _build_graph_model(
    settings: Settings,
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
):
    return build_task_chat_model(
        settings,
        prefix="graph_extraction",
        temperature=temperature,
        max_tokens=max_tokens,
        create_model_fn=create_model,
    )


def _make_invoke_messages_fn(model: Any):
    def _invoke_messages(messages: list[dict[str, str]]) -> tuple[str, str | None]:
        lc_msgs = [(m.get("role", "user"), m.get("content", "")) for m in messages]
        resp = model.invoke(lc_msgs)
        content = str(getattr(resp, "content", resp))
        meta = getattr(resp, "response_metadata", None) or {}
        finish_reason = meta.get("finish_reason") if isinstance(meta, dict) else None
        return content, str(finish_reason) if finish_reason is not None else None

    return _invoke_messages


def _serialize_graph_config(kb: KnowledgeBase, settings: Settings) -> dict[str, Any]:
    cfg = dict(kb.retrieval_config or {})
    default_enabled = bool(getattr(settings, "kb_default_graph_enabled", False))
    default_mode = str(getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE))
    ext_cfg = parse_extract_config(cfg, default_enabled=default_enabled, default_mode=default_mode)
    raw_types = cfg.get("entity_types")
    entity_types = (
        [t for t in raw_types if t in ENTITY_TYPES]
        if isinstance(raw_types, list)
        else sorted(ENTITY_TYPES)
    )
    neo4j_enabled = bool(getattr(settings, "neo4j_enable", False))
    return {
        "knowledge_base_id": kb.id,
        "graph_enabled": ext_cfg.enabled,
        "extraction_mode": ext_cfg.extraction_mode,
        "entity_types": entity_types or sorted(ENTITY_TYPES),
        "graph_hops": int(cfg.get("graph_hops", 2) or 2),
        "graph_chunk_ratio": _resolve_chunk_ratio(cfg),
        "tags": ext_cfg.tags,
        "text": ext_cfg.text,
        "nodes": ext_cfg.nodes,
        "relations": ext_cfg.relations,
        "custom_instructions": ext_cfg.custom_instructions,
        "available_entity_types": sorted(ENTITY_TYPES),
        "graph_backend": get_graph_backend_name(settings),
        "neo4j_enabled": neo4j_enabled,
        "neo4j_available": neo4j_enabled,
    }


@router.get("/graph-config")
def get_graph_config(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return _serialize_graph_config(kb, settings)


@router.put("/graph-config")
def update_graph_config(
    knowledge_base_id: str,
    payload: GraphConfigUpdate,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    cleaned_types = [t for t in dict.fromkeys(payload.entity_types) if t in ENTITY_TYPES]
    if not cleaned_types:
        cleaned_types = sorted(ENTITY_TYPES)
    cfg = dict(kb.retrieval_config or {})
    cfg["graph_enabled"] = payload.graph_enabled
    cfg["entity_types"] = cleaned_types
    cfg["graph_hops"] = payload.graph_hops
    cfg["graph_chunk_ratio"] = round(float(payload.graph_chunk_ratio), 4)
    if payload.extraction_mode is not None:
        cfg["extraction_mode"] = payload.extraction_mode
    if payload.tags is not None:
        cfg["tags"] = [str(t).strip()[:64] for t in dict.fromkeys(payload.tags) if str(t).strip()]
    if payload.text is not None:
        cfg["text"] = payload.text.strip()[:5000]
    if payload.nodes is not None:
        cfg["nodes"] = payload.nodes[:100]
    if payload.relations is not None:
        cfg["relations"] = payload.relations[:200]
    if payload.custom_instructions is not None:
        cfg["custom_instructions"] = payload.custom_instructions.strip()[:4000]
    kb.retrieval_config = cfg
    session.commit()
    return _serialize_graph_config(kb, settings)


@router.post("/graph/extract/fabri-tag")
def fabri_tag_endpoint(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    """对齐 WeKnora FabriTag：随机推荐一组关系标签，辅助快速配置 ExtractConfig。"""
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    pool = list(WEKNORA_TAG_OPTIONS)
    random.shuffle(pool)
    count = random.randint(2, min(6, len(pool)))
    return {"tags": pool[:count]}


@router.post("/graph/extract/fabri-text")
def fabri_text_endpoint(
    knowledge_base_id: str,
    payload: GraphFabriTextRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    """对齐 WeKnora FabriText：依据标签生成一段 50–200 字示例文本。"""
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not has_graph_llm_configured(settings):
        raise HTTPException(status_code=503, detail="LLM 未配置")
    clean_tags = [str(t).strip() for t in payload.tags if str(t).strip()]
    prompt = (
        WEKNORA_FABRI_TEXT_WITH_TAG % str(clean_tags)
        if clean_tags
        else WEKNORA_FABRI_TEXT_NO_TAG
    )
    model = _build_graph_model(settings, temperature=0.3, max_tokens=4096)
    try:
        resp = model.invoke([("user", prompt)])
        text = str(getattr(resp, "content", resp)).strip()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"生成示例文本失败: {exc}") from None
    return {"text": text}


@router.post("/graph/extract/text-relation")
def extract_text_relation_endpoint(
    knowledge_base_id: str,
    payload: GraphExtractTextRelationRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    """对齐 WeKnora ExtractTextRelations：按标签试提取示例文本中的节点与关系。"""
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not has_graph_llm_configured(settings):
        raise HTTPException(status_code=503, detail="LLM 未配置")
    model = _build_graph_model(settings)
    try:
        result = extract_text_relations_preview(
            text=payload.text,
            tags=payload.tags,
            invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
            invoke_messages_fn=_make_invoke_messages_fn(model),
            custom_instructions=payload.custom_instructions,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"文本关系试提取失败: {exc}") from None
    return result


@router.post("/graph-search")
def search_graph_endpoint(
    knowledge_base_id: str,
    payload: GraphSearchRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    cfg = kb.retrieval_config or {}
    if cfg.get("graph_enabled") is False:
        raise HTTPException(status_code=409, detail="知识图谱已关闭")

    store = _resolve_graph_store(session, settings)
    terms = extract_query_entities(payload.query)
    if payload.query.strip() not in terms:
        terms.insert(0, payload.query.strip())
    res = graph_search(
        session,
        knowledge_base_id=knowledge_base_id,
        query_terms=terms,
        hops=payload.hops,
        limit=payload.max_nodes,
        max_relations=payload.max_relations,
        max_source_chunks=payload.max_source_chunks,
        graph_store=store,
    )
    return {
        "knowledge_base_id": knowledge_base_id,
        "query": payload.query.strip(),
        "entities": res.entities,
        "relations": res.relations,
        "triples": res.triples,
        "source_chunks": res.source_chunks,
        "meta": res.meta,
    }


@router.get("/graph")
def get_graph_endpoint(
    knowledge_base_id: str,
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=120, ge=1, le=300),
    max_relations: int = Query(default=400, ge=1, le=1000),
    include_isolated: bool = Query(default=True),
    sort_by: Literal["degree", "chunks", "name"] = Query(default="degree"),
    source_id: str | None = Query(default=None, max_length=64),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    store = _resolve_graph_store(session, settings)
    return get_kb_graph_overview(
        session,
        knowledge_base_id=knowledge_base_id,
        query=q,
        limit=limit,
        max_relations=max_relations,
        include_isolated=include_isolated,
        sort_by=sort_by,
        source_id=(source_id or "").strip() or None,
        graph_store=store,
    )


@router.get("/graph/ego")
def get_graph_ego_endpoint(
    knowledge_base_id: str,
    entity_id: str = Query(min_length=1, max_length=200),
    hops: int = Query(default=1, ge=1, le=3),
    max_nodes: int = Query(default=40, ge=1, le=200),
    max_relations: int = Query(default=120, ge=1, le=500),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    """以指定实体为中心展开 k-hop Ego 子图（供双击聚焦与 Bloom 扩展）。"""
    store = _resolve_graph_store(session, settings)
    return get_kb_graph_ego(
        session,
        knowledge_base_id=knowledge_base_id,
        entity_id=entity_id,
        hops=hops,
        max_nodes=max_nodes,
        max_relations=max_relations,
        graph_store=store,
    )


@router.get("/graph/entities/{entity_id}")
def get_graph_entity_detail_endpoint(
    knowledge_base_id: str,
    entity_id: str,
    max_source_chunks: int = Query(default=12, ge=1, le=30),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    """返回单个实体的完整属性、入边/出边与原文证据切片（供右侧详情抽屉展示）。"""
    store = _resolve_graph_store(session, settings)
    detail = get_kb_entity_detail(
        session,
        knowledge_base_id=knowledge_base_id,
        entity_id=entity_id,
        max_source_chunks=max_source_chunks,
        graph_store=store,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="实体不存在")
    return detail


@router.post("/graph/test-build")
def test_build_graph_endpoint(
    knowledge_base_id: str,
    payload: GraphTestBuildRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    """只读小样本测试构建：均匀抽样少量切片调用 LLM 预览实体与关系，不改动数据库图谱。"""
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not has_graph_llm_configured(settings):
        raise HTTPException(status_code=503, detail="LLM 未配置")

    target_source_id = (payload.source_id or "").strip()
    if not target_source_id:
        row = session.execute(
            select(KnowledgeSource.id, func.count(KnowledgeChunk.id).label("cnt"))
            .outerjoin(
                KnowledgeChunk,
                (KnowledgeChunk.source_id == KnowledgeSource.id)
                & or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            )
            .where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
            .group_by(KnowledgeSource.id)
            .order_by(func.count(KnowledgeChunk.id).asc())
            .limit(1)
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="当前知识库没有已就绪的来源文档")
        target_source_id = str(row[0])

    cfg = kb.retrieval_config or {}
    chunk_ratio = _resolve_chunk_ratio(cfg)
    ext_cfg = parse_extract_config(
        cfg,
        default_enabled=bool(getattr(settings, "kb_default_graph_enabled", False)),
        default_mode=str(getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE)),
    )
    active_mode = payload.extraction_mode or ext_cfg.extraction_mode
    raw_types = (
        payload.entity_types if payload.entity_types is not None else cfg.get("entity_types")
    )
    entity_types = (
        [t for t in raw_types if t in ENTITY_TYPES]
        if isinstance(raw_types, list)
        else None
    ) or None
    model = _build_graph_model(settings)
    unit_mode = str(
        getattr(settings, "graph_extraction_unit", DEFAULT_GRAPH_EXTRACTION_UNIT)
    )
    try:
        preview = preview_source_graph(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=target_source_id,
            invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
            invoke_messages_fn=_make_invoke_messages_fn(model),
            entity_types=entity_types,
            sample_chunks=payload.sample_chunks,
            chunk_ratio=chunk_ratio,
            extraction_mode=active_mode,
            extraction_unit=unit_mode,
            extract_config=ext_cfg,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"测试构建失败: {exc}") from None

    kb_sources = list(
        session.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    kb_total_chunks = 0
    kb_full_chunks = 0
    for s in kb_sources:
        src_chunks = list(
            session.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.source_id == s.id)
                .order_by(KnowledgeChunk.sequence)
            ).all()
        )
        cnt = len(build_graph_extraction_units(src_chunks, extraction_unit=unit_mode))
        kb_total_chunks += cnt
        kb_full_chunks += compute_chunk_target_count(cnt, chunk_ratio=chunk_ratio)

    return {
        "knowledge_base_id": knowledge_base_id,
        **preview,
        "kb_total_chunks": kb_total_chunks,
        "kb_full_build_chunks": kb_full_chunks,
    }


@router.post("/graph/rebuild")
def rebuild_graph_endpoint(
    knowledge_base_id: str,
    payload: GraphRebuildRequest,
    async_process: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not has_graph_llm_configured(settings):
        raise HTTPException(status_code=503, detail="LLM 未配置")
    if async_process:
        active = find_active_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="graph_rebuild",
        )
        if active is not None:
            return {
                "knowledge_base_id": knowledge_base_id,
                "status": "running",
                "already_running": True,
                "task_id": active.celery_task_id,
                "job_id": active.id,
                "job": serialize_kb_job(active),
            }
        job = create_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="graph_rebuild",
            stage="queued",
            message=(
                "已加入知识图谱断点续跑队列…"
                if payload.resume
                else "已加入全量知识图谱重建队列…"
            ),
            created_by=user.id,
        )
        session.commit()
        try:
            task = rebuild_kb_graph_task.delay(knowledge_base_id, job.id, payload.resume)
        except Exception as exc:
            JobProgressReporter(job.id).fail(str(exc), message="异步任务队列不可用")
            raise HTTPException(status_code=503, detail="异步任务队列不可用") from None
        task_id = getattr(task, "id", None)
        attach_celery_task_id(session, job.id, task_id)
        session.refresh(job)
        return {
            "knowledge_base_id": knowledge_base_id,
            "status": "queued",
            "task_id": task_id,
            "job_id": job.id,
            "job": serialize_kb_job(job),
        }
    model = _build_graph_model(settings)
    cfg = kb.retrieval_config or {}
    ext_cfg = parse_extract_config(
        cfg,
        default_enabled=bool(getattr(settings, "kb_default_graph_enabled", False)),
        default_mode=str(getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE)),
    )
    entity_types = cfg.get("entity_types") if isinstance(cfg.get("entity_types"), list) else None
    store = _resolve_graph_store(session, settings)

    try:
        with kb_graph_lock(session, knowledge_base_id, timeout_sec=0):
            stats = rebuild_kb_graph(
                session,
                knowledge_base_id=knowledge_base_id,
                invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
                invoke_messages_fn=_make_invoke_messages_fn(model),
                entity_types=entity_types,
                chunk_ratio=_resolve_chunk_ratio(cfg),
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
                graph_store=store,
                resume=payload.resume,
                checkpoint_dir=(
                    Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
                    / "_graph_checkpoints"
                ),
            )
            session.commit()
    except TimeoutError:
        raise HTTPException(
            status_code=409,
            detail="该知识库正在构建或重建图谱，请稍后再试",
        ) from None
    return {"knowledge_base_id": knowledge_base_id, **stats}


@router.post("/sources/{source_id}/graph/rebuild")
def rebuild_source_graph_endpoint(
    knowledge_base_id: str,
    source_id: str,
    async_process: bool = Query(default=True),
    resume: bool = Query(default=False),
    session: Session = Depends(get_db),
    user: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    """仅重建单篇文档的知识图谱，不影响同知识库内已就绪的其他文档。"""
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    source = session.get(KnowledgeSource, source_id)
    if (
        source is None
        or source.knowledge_base_id != knowledge_base_id
        or source.status == "deleted"
    ):
        raise HTTPException(status_code=404, detail="来源不存在")
    if source.status != "ready":
        raise HTTPException(status_code=409, detail="请等待文档向量化就绪后再重建图谱")
    if source.graph_status == "building":
        active = find_active_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            job_type="graph_source",
            source_id=source_id,
        )
        if active is not None:
            return {
                "knowledge_base_id": knowledge_base_id,
                "source_id": source_id,
                "status": "running",
                "already_running": True,
                "graph_status": "building",
                "task_id": active.celery_task_id,
                "job_id": active.id,
                "job": serialize_kb_job(active),
            }
        raise HTTPException(status_code=409, detail="该文档正在构建图谱，请稍后再试")
    if not has_graph_llm_configured(settings):
        raise HTTPException(status_code=503, detail="LLM 未配置")

    if async_process:
        source.graph_status = "building"
        source.graph_error = None
        job = create_kb_job(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            job_type="graph_source",
            stage="queued",
            message=f"已加入图谱构建队列：{source.filename}",
            metrics={"filename": source.filename},
            created_by=user.id,
        )
        session.commit()
        try:
            task = rebuild_source_graph_task.delay(knowledge_base_id, source_id, job.id, resume)
        except Exception as exc:
            source.graph_status = "failed"
            source.graph_error = "异步任务队列不可用"
            session.commit()
            JobProgressReporter(job.id).fail(str(exc), message="异步任务队列不可用")
            raise HTTPException(status_code=503, detail="异步任务队列不可用") from None
        task_id = getattr(task, "id", None)
        attach_celery_task_id(session, job.id, task_id)
        session.refresh(job)
        return {
            "knowledge_base_id": knowledge_base_id,
            "source_id": source_id,
            "status": "queued",
            "graph_status": "building",
            "task_id": task_id,
            "job_id": job.id,
            "job": serialize_kb_job(job),
        }

    model = _build_graph_model(settings)
    cfg = kb.retrieval_config or {}
    ext_cfg = parse_extract_config(
        cfg,
        default_enabled=bool(getattr(settings, "kb_default_graph_enabled", False)),
        default_mode=str(getattr(settings, "graph_extraction_mode", DEFAULT_GRAPH_EXTRACTION_MODE)),
    )
    entity_types = cfg.get("entity_types") if isinstance(cfg.get("entity_types"), list) else None
    store = _resolve_graph_store(session, settings)

    try:
        with kb_graph_lock(session, knowledge_base_id, timeout_sec=0):
            source.graph_status = "building"
            source.graph_error = None
            session.commit()
            try:
                stats = extract_source_graph(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    source_id=source_id,
                    invoke_fn=lambda p: str(getattr(model.invoke([p]), "content", "")),
                    invoke_messages_fn=_make_invoke_messages_fn(model),
                    entity_types=entity_types,
                    chunk_ratio=_resolve_chunk_ratio(cfg),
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
                    graph_store=store,
                    resume=resume,
                    checkpoint_dir=(
                        Path(getattr(settings, "kb_asset_dir", Path("data/kb_assets")))
                        / "_graph_checkpoints"
                    ),
                )
                source.graph_status = "ready"
                source.graph_error = None
                session.commit()
            except Exception as exc:
                session.rollback()
                refreshed = session.get(KnowledgeSource, source_id)
                if refreshed is not None:
                    refreshed.graph_status = "failed"
                    refreshed.graph_error = f"{type(exc).__name__}: {exc}"[:500]
                    session.commit()
                raise HTTPException(status_code=502, detail=f"图谱重建失败: {exc}") from None
    except TimeoutError:
        raise HTTPException(
            status_code=409,
            detail="该知识库正在构建或重建图谱，请稍后再试",
        ) from None
    return {
        "knowledge_base_id": knowledge_base_id,
        "source_id": source_id,
        "graph_status": "ready",
        **stats,
    }
