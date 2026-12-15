"""两阶段知识图谱抽取与索引化增量维护（基于 GraphStore 协议）。"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.core.ports import GraphStore
from backend.app.services.graph_rag.store import MySQLGraphStore
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource

logger = logging.getLogger(__name__)

ENTITY_TYPES = frozenset({
    "Person",
    "Organization",
    "Location",
    "Product",
    "Event",
    "Date",
    "Work",
    "Concept",
    "Resource",
    "Category",
    "Operation",
})


@dataclass(frozen=True)
class Triple:
    subject: str
    predicate: str
    object: str
    subject_type: str = "Concept"
    object_type: str = "Concept"


@dataclass(frozen=True)
class ExtractedEntity:
    title: str
    entity_type: str
    description: str


@dataclass(frozen=True)
class ExtractedRelation:
    source: str
    target: str
    description: str
    strength: float


TRIPLE_PROMPT = (
    "从以下技术文档片段中抽取关键实体关系三元组，仅返回 JSON 数组，"
    "每项包含 subject, predicate, object, subject_type, object_type 字段：\n\n{content}"
)

ENTITY_EXTRACT_PROMPT = (
    "Extract all entities from the text using ONLY EntityTypes: "
    "[{entity_types}].\n"
    "Output ONLY a JSON array of objects with fields: title, type, description.\n\n{content}"
)

RELATION_EXTRACT_PROMPT = (
    "Given the extracted entities {entities_json} and the source text below, "
    "extract explicit relationships between those entities.\n"
    "Output ONLY a JSON array of objects with fields: source, target, description, "
    "strength (integer 1-10).\n\n{content}"
)


def _strip_code_fence(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    return text


def parse_triples_json(raw: str) -> list[Triple]:
    """Parse strict JSON array into validated Triple objects."""
    data = json.loads(_strip_code_fence(raw))
    if not isinstance(data, list):
        raise ValueError("triple extraction output must be a JSON array")
    triples: list[Triple] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        subj = str(item.get("subject", "")).strip()
        pred = str(item.get("predicate", "")).strip()
        obj = str(item.get("object", "")).strip()
        if not subj or not pred or not obj:
            continue
        triples.append(
            Triple(
                subject=subj[:200],
                predicate=pred[:120],
                object=obj[:200],
                subject_type=str(item.get("subject_type", "Concept")).strip()[:64] or "Concept",
                object_type=str(item.get("object_type", "Concept")).strip()[:64] or "Concept",
            )
        )
    return triples


def parse_entities_json(
    raw: str, *, allowed_types: Sequence[str] | frozenset[str] = ENTITY_TYPES
) -> list[ExtractedEntity]:
    """Parse WeKnora entity extraction JSON array, enforcing canonical EntityTypes."""
    data = json.loads(_strip_code_fence(raw))
    if not isinstance(data, list):
        raise ValueError("entity extraction output must be a JSON array")
    type_set = frozenset(allowed_types) or ENTITY_TYPES
    entities: list[ExtractedEntity] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()[:200]
        etype = str(item.get("type", "")).strip()
        if not title or etype not in type_set or title in seen:
            continue
        seen.add(title)
        desc = str(item.get("description", "")).strip()
        entities.append(ExtractedEntity(title=title, entity_type=etype, description=desc))
    return entities


def parse_relations_json(
    raw: str, *, valid_titles: set[str]
) -> list[ExtractedRelation]:
    """Parse WeKnora relationship extraction JSON array, filtering to known entities."""
    data = json.loads(_strip_code_fence(raw))
    if not isinstance(data, list):
        raise ValueError("relationship extraction output must be a JSON array")
    relations: list[ExtractedRelation] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source", "")).strip()
        dst = str(item.get("target", "")).strip()
        desc = str(item.get("description", "")).strip()[:120]
        if not src or not dst or src == dst or not desc:
            continue
        if src not in valid_titles or dst not in valid_titles:
            continue
        raw_strength = item.get("strength", 5.0)
        try:
            strength = max(1.0, min(10.0, float(raw_strength)))
        except (TypeError, ValueError):
            strength = 5.0
        relations.append(
            ExtractedRelation(source=src, target=dst, description=desc, strength=strength)
        )
    return relations


def _resolve_chunk_source_id(
    session: Session, chunk_id: str, explicit_source_id: str | None
) -> str:
    if explicit_source_id and explicit_source_id.strip():
        return explicit_source_id
    found = session.scalar(select(KnowledgeChunk.source_id).where(KnowledgeChunk.id == chunk_id))
    return str(found or chunk_id)


def extract_and_store_triples(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> list[Triple]:
    """Single-call triple extraction (compat wrapper) writing indexed GraphStore evidence."""
    if not content.strip():
        return []
    raw = invoke_fn(TRIPLE_PROMPT.format(content=content))
    triples = parse_triples_json(raw)
    if not triples:
        return []

    resolved_source_id = _resolve_chunk_source_id(session, chunk_id, source_id)
    store = graph_store or MySQLGraphStore(session)
    entity_rows: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for t in triples:
        if t.subject not in seen_names:
            seen_names.add(t.subject)
            entity_rows.append({"title": t.subject, "type": t.subject_type, "description": ""})
        if t.object not in seen_names:
            seen_names.add(t.object)
            entity_rows.append({"title": t.object, "type": t.object_type, "description": ""})
    relation_rows = [
        {"source": t.subject, "target": t.object, "relation_type": t.predicate, "weight": 1.0}
        for t in triples
    ]
    store.save_chunk_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=resolved_source_id,
        chunk_id=chunk_id,
        entities=entity_rows,
        relations=relation_rows,
    )
    return triples


def extract_graph_two_stage(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> tuple[list[ExtractedEntity], list[ExtractedRelation]]:
    """两阶段图谱抽取：实体抽取 -> 约束关系抽取 -> 通过 GraphStore 写入证据与 PMI 权重。"""
    if not content.strip():
        return [], []

    allowed = tuple(t for t in (entity_types or ()) if t in ENTITY_TYPES) or tuple(
        sorted(ENTITY_TYPES)
    )
    entities = parse_entities_json(
        invoke_fn(
            ENTITY_EXTRACT_PROMPT.format(
                entity_types=", ".join(allowed),
                content=content,
            )
        ),
        allowed_types=allowed,
    )
    if not entities:
        return [], []

    relations: list[ExtractedRelation] = []
    if len(entities) >= 2:
        entities_json = json.dumps(
            [{"title": e.title, "type": e.entity_type} for e in entities],
            ensure_ascii=False,
        )
        relations = parse_relations_json(
            invoke_fn(
                RELATION_EXTRACT_PROMPT.format(
                    entities_json=entities_json, content=content
                )
            ),
            valid_titles={e.title for e in entities},
        )

    resolved_source_id = _resolve_chunk_source_id(session, chunk_id, source_id)
    store = graph_store or MySQLGraphStore(session)
    store.save_chunk_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=resolved_source_id,
        chunk_id=chunk_id,
        entities=[
            {"title": e.title, "type": e.entity_type, "description": e.description}
            for e in entities
        ],
        relations=[
            {
                "source": r.source,
                "target": r.target,
                "description": r.description,
                "strength": r.strength,
            }
            for r in relations
        ],
    )
    return entities, relations


def extract_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
    chunk_limit: int = 100,
    graph_store: GraphStore | None = None,
) -> dict[str, int]:
    """对单文档的非父块切片执行幂等增量图谱抽取（重抽前自动先清理该来源旧证据）。"""
    store = graph_store or MySQLGraphStore(session)
    # 先撤回同 source_id 的历史图谱证据，确保 retry/force_reparse 后无旧切片残留
    store.delete_source_graph(knowledge_base_id=knowledge_base_id, source_id=source_id)

    chunks = list(
        session.scalars(
            select(KnowledgeChunk)
            .where(
                KnowledgeChunk.source_id == source_id,
                or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            )
            .order_by(KnowledgeChunk.sequence)
            .limit(max(1, chunk_limit))
        ).all()
    )
    entities_count = 0
    relations_count = 0
    processed_chunks = 0
    for chunk in chunks:
        if not chunk.content.strip():
            continue
        try:
            ents, rels = extract_graph_two_stage(
                session,
                knowledge_base_id=knowledge_base_id,
                chunk_id=chunk.id,
                content=chunk.content,
                invoke_fn=invoke_fn,
                entity_types=entity_types,
                source_id=source_id,
                graph_store=store,
            )
            entities_count += len(ents)
            relations_count += len(rels)
            processed_chunks += 1
        except (ValueError, json.JSONDecodeError, TypeError) as exc:
            logger.warning("Skipping chunk %s graph parse error: %s", chunk.id, exc)
    session.flush()
    return {
        "chunks_processed": processed_chunks,
        "entities_extracted": entities_count,
        "relations_extracted": relations_count,
    }


def delete_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    graph_store: GraphStore | None = None,
) -> dict[str, int]:
    """通过 GraphStore 索引化证据表精准撤回单个来源文档的图谱贡献。"""
    store = graph_store or MySQLGraphStore(session)
    return store.delete_source_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=source_id,
    )


def rebuild_kb_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
    graph_store: GraphStore | None = None,
) -> dict[str, int]:
    """清空并基于当前所有 ready 文档重建知识库图谱与证据表。"""
    store = graph_store or MySQLGraphStore(session)
    store.clear_kb_graph(knowledge_base_id=knowledge_base_id)

    sources = list(
        session.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    totals = {"sources_processed": 0, "chunks_processed": 0, "entities": 0, "relations": 0}
    for src in sources:
        src.graph_status = "building"
        src.graph_error = None
        session.flush()
        try:
            res = extract_source_graph(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=src.id,
                invoke_fn=invoke_fn,
                entity_types=entity_types,
                graph_store=store,
            )
            src.graph_status = "ready"
            totals["sources_processed"] += 1
            totals["chunks_processed"] += res["chunks_processed"]
            totals["entities"] += res["entities_extracted"]
            totals["relations"] += res["relations_extracted"]
        except Exception as exc:
            src.graph_status = "failed"
            src.graph_error = f"{type(exc).__name__}: {exc}"[:500]
            logger.warning("Rebuilding graph failed for source=%s: %s", src.id, exc)
    session.flush()
    return totals
