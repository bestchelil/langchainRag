"""Knowledge Graph APIs: search, visualization overview, config, and rebuild."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.graph_rag import (
    ENTITY_TYPES,
    extract_query_entities,
    get_kb_graph_overview,
    graph_search,
    rebuild_kb_graph,
)
from backend.app.services.kb_pipeline import rebuild_kb_graph_task
from backend.app.services.model_factory import create_model
from backend.db.knowledge_models import KbRole, KnowledgeBase
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(prefix="/knowledge-bases/{knowledge_base_id}", tags=["graph"])


class GraphSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200)
    hops: int = Field(default=2, ge=0, le=3)
    max_nodes: int = Field(default=20, ge=1, le=100)
    max_relations: int = Field(default=50, ge=1, le=200)
    max_source_chunks: int = Field(default=20, ge=1, le=50)


class GraphConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph_enabled: bool
    entity_types: list[str] = Field(default_factory=lambda: sorted(ENTITY_TYPES))
    graph_hops: int = Field(default=2, ge=1, le=3)


class GraphRebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_model_costs: Literal[True]

    @field_validator("confirm_model_costs", mode="before")
    @classmethod
    def _require_true(cls, value):
        if value is not True:
            raise ValueError("explicit consent required")
        return value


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
    cfg = dict(kb.retrieval_config or {})
    default_enabled = bool(getattr(settings, "kb_default_graph_enabled", False))
    raw_types = cfg.get("entity_types")
    entity_types = (
        [t for t in raw_types if t in ENTITY_TYPES]
        if isinstance(raw_types, list)
        else sorted(ENTITY_TYPES)
    )
    return {
        "knowledge_base_id": knowledge_base_id,
        "graph_enabled": bool(cfg.get("graph_enabled", default_enabled)),
        "entity_types": entity_types or sorted(ENTITY_TYPES),
        "graph_hops": int(cfg.get("graph_hops", 2) or 2),
        "available_entity_types": sorted(ENTITY_TYPES),
    }


@router.put("/graph-config")
def update_graph_config(
    knowledge_base_id: str,
    payload: GraphConfigUpdate,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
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
    kb.retrieval_config = cfg
    session.commit()
    return {
        "knowledge_base_id": knowledge_base_id,
        "graph_enabled": payload.graph_enabled,
        "entity_types": cleaned_types,
        "graph_hops": payload.graph_hops,
    }


@router.post("/graph-search")
def search_graph_endpoint(
    knowledge_base_id: str,
    payload: GraphSearchRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    cfg = kb.retrieval_config or {}
    if cfg.get("graph_enabled") is False:
        raise HTTPException(status_code=409, detail="知识图谱已关闭")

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
    limit: int = Query(default=80, ge=1, le=200),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
):
    return get_kb_graph_overview(
        session,
        knowledge_base_id=knowledge_base_id,
        query=q,
        limit=limit,
    )


@router.post("/graph/rebuild")
def rebuild_graph_endpoint(
    knowledge_base_id: str,
    payload: GraphRebuildRequest,
    async_process: bool = Query(default=False),
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not settings.deepseek_api_key.strip():
        raise HTTPException(status_code=503, detail="LLM 未配置")
    if async_process:
        try:
            task = rebuild_kb_graph_task.delay(knowledge_base_id)
        except Exception:
            raise HTTPException(status_code=503, detail="异步任务队列不可用") from None
        return {
            "knowledge_base_id": knowledge_base_id,
            "status": "queued",
            "task_id": getattr(task, "id", None),
        }
    model = create_model(temperature=0.1, max_tokens=2000, settings=settings)
    cfg = kb.retrieval_config or {}
    entity_types = cfg.get("entity_types") if isinstance(cfg.get("entity_types"), list) else None

    def _invoke(prompt: str) -> str:
        resp = model.invoke([prompt])
        return str(getattr(resp, "content", resp))

    stats = rebuild_kb_graph(
        session,
        knowledge_base_id=knowledge_base_id,
        invoke_fn=_invoke,
        entity_types=entity_types,
    )
    session.commit()
    return {"knowledge_base_id": knowledge_base_id, **stats}
