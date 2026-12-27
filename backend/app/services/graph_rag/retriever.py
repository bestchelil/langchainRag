"""知识图谱多跳子图检索与总览服务（基于 GraphStore 索引证据表）。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from backend.app.core.ports import GraphStore
from backend.app.services.graph_rag.factory import get_graph_store
from backend.app.services.tokenizer_zh import tokenize_zh

_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,64}")


def extract_query_entities(
    query: str,
    *,
    invoke_fn: Callable[[str], str] | None = None,
) -> list[str]:
    """从自然语言问题中提取候选实体词、英文标识符与中文分词关键词。"""
    q = query.strip()
    if not q:
        return []
    terms: list[str] = []
    if invoke_fn is not None:
        try:
            prompt = (
                "Based on the user's question, extract key entity or technical concept names "
                "prioritized by closeness to the core topic.\n"
                'Output ONLY a JSON array of objects like [{"entity": "..."}] '
                "or short strings.\n"
                f"# Question\nQ: {q}\nA: "
            )
            raw = invoke_fn(prompt).strip()
            raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
            if raw.startswith("```"):
                lines = raw.splitlines()
                if len(lines) >= 2 and lines[-1].strip() == "```":
                    raw = "\n".join(lines[1:-1]).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        val = str(
                            item.get("entity")
                            or item.get("name")
                            or item.get("title")
                            or ""
                        ).strip()
                        if val:
                            terms.append(val)
                    elif str(item).strip():
                        terms.append(str(item).strip())
        except Exception:
            pass
    for ident in _IDENT_RE.findall(q):
        terms.append(ident)
    for tok in tokenize_zh(q).split():
        if len(tok.strip()) >= 2:
            terms.append(tok.strip())
    if len(q) <= 80:
        terms.append(q)
    return list(dict.fromkeys(terms))


@dataclass(frozen=True)
class GraphSearchResult:
    """图谱子图检索标准结果（同时支撑前端图谱渲染与 HybridGraphRetriever 融合）。"""

    entities: list[dict]
    relations: list[dict]
    chunk_ids: list[str]
    source_chunks: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    triples: list[dict] = field(default_factory=list)


def graph_search(
    session: Session,
    *,
    knowledge_base_id: str,
    query_terms: list[str],
    hops: int = 2,
    limit: int = 20,
    max_relations: int = 50,
    max_source_chunks: int = 20,
    graph_store: GraphStore | None = None,
) -> GraphSearchResult:
    """委托 GraphStore 执行受控 k-hop 子图查询与 ready 证据切片回捞。"""
    store = graph_store or get_graph_store(session)
    data = store.search_subgraph(
        knowledge_base_id=knowledge_base_id,
        query_terms=query_terms,
        hops=hops,
        limit=limit,
        max_relations=max_relations,
        max_source_chunks=max_source_chunks,
    )
    return GraphSearchResult(
        entities=list(data.get("entities") or []),
        relations=list(data.get("relations") or []),
        chunk_ids=list(data.get("chunk_ids") or []),
        source_chunks=list(data.get("source_chunks") or []),
        meta=dict(data.get("meta") or {}),
        triples=list(data.get("triples") or []),
    )


def get_kb_graph_overview(
    session: Session,
    *,
    knowledge_base_id: str,
    query: str | None = None,
    limit: int = 120,
    max_relations: int = 400,
    include_isolated: bool = True,
    sort_by: str = "degree",
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> dict[str, Any]:
    """返回统一对齐前端的图谱总览结构（entities / relations / stats / meta）。"""
    store = graph_store or get_graph_store(session)
    return store.get_overview(
        knowledge_base_id=knowledge_base_id,
        query=query,
        limit=limit,
        max_relations=max_relations,
        include_isolated=include_isolated,
        sort_by=sort_by,
        source_id=source_id,
    )


def get_kb_graph_ego(
    session: Session,
    *,
    knowledge_base_id: str,
    entity_id: str,
    hops: int = 1,
    max_nodes: int = 40,
    max_relations: int = 120,
    graph_store: Any = None,
) -> dict[str, Any]:
    """返回单个实体的 Ego 邻域子图（供双击聚焦与 Bloom 展开）。"""
    store = graph_store or get_graph_store(session)
    return store.get_ego_subgraph(
        knowledge_base_id=knowledge_base_id,
        entity_id=entity_id,
        hops=hops,
        max_nodes=max_nodes,
        max_relations=max_relations,
    )


def get_kb_entity_detail(
    session: Session,
    *,
    knowledge_base_id: str,
    entity_id: str,
    max_source_chunks: int = 12,
    graph_store: Any = None,
) -> dict[str, Any] | None:
    """返回实体属性、入边/出边与已校验的原文证据切片。"""
    store = graph_store or get_graph_store(session)
    return store.get_entity_detail(
        knowledge_base_id=knowledge_base_id,
        entity_id=entity_id,
        max_source_chunks=max_source_chunks,
    )
