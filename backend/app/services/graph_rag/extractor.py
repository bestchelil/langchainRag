"""Two-stage entity & relationship extraction ported from WeKnora graph.go."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import delete, inspect, or_, select
from sqlalchemy.orm import Session

from backend.db.graph_models import KgEntity, KgRelation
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

PMI_WEIGHT = 0.6
STRENGTH_WEIGHT = 0.4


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


def _upsert_entity(
    session: Session,
    *,
    knowledge_base_id: str,
    name: str,
    entity_type: str,
    chunk_id: str,
    description: str | None = None,
) -> KgEntity:
    entity = session.scalar(
        select(KgEntity).where(
            KgEntity.knowledge_base_id == knowledge_base_id,
            KgEntity.name == name,
        )
    )
    if entity is None:
        entity = KgEntity(
            knowledge_base_id=knowledge_base_id,
            name=name,
            entity_type=entity_type,
            description=description,
            source_chunk_ids=[chunk_id],
        )
        session.add(entity)
        session.flush()
        return entity

    chunks = list(entity.source_chunk_ids or [])
    if chunk_id not in chunks:
        chunks.append(chunk_id)
        entity.source_chunk_ids = chunks
    if description and not entity.description:
        entity.description = description
    return entity


def extract_and_store_triples(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
) -> list[Triple]:
    """Single-call triple extraction (compat wrapper) into KgEntity / KgRelation."""
    if not content.strip():
        return []
    raw = invoke_fn(TRIPLE_PROMPT.format(content=content))
    triples = parse_triples_json(raw)
    for t in triples:
        src = _upsert_entity(
            session,
            knowledge_base_id=knowledge_base_id,
            name=t.subject,
            entity_type=t.subject_type,
            chunk_id=chunk_id,
        )
        dst = _upsert_entity(
            session,
            knowledge_base_id=knowledge_base_id,
            name=t.object,
            entity_type=t.object_type,
            chunk_id=chunk_id,
        )
        session.add(
            KgRelation(
                knowledge_base_id=knowledge_base_id,
                source_entity_id=src.id,
                target_entity_id=dst.id,
                relation_type=t.predicate,
                source_chunk_id=chunk_id,
            )
        )
    session.flush()
    return triples


def _upsert_relation(
    session: Session,
    *,
    knowledge_base_id: str,
    source_entity_id: str,
    target_entity_id: str,
    relation_type: str,
    weight: float,
    chunk_id: str,
) -> KgRelation:
    existing = session.scalar(
        select(KgRelation).where(
            KgRelation.knowledge_base_id == knowledge_base_id,
            KgRelation.source_entity_id == source_entity_id,
            KgRelation.target_entity_id == target_entity_id,
            KgRelation.relation_type == relation_type,
        )
    )
    if existing is not None:
        existing.weight = max(float(existing.weight or 0.0), weight)
        if not existing.source_chunk_id:
            existing.source_chunk_id = chunk_id
        return existing
    row = KgRelation(
        knowledge_base_id=knowledge_base_id,
        source_entity_id=source_entity_id,
        target_entity_id=target_entity_id,
        relation_type=relation_type,
        weight=weight,
        source_chunk_id=chunk_id,
    )
    session.add(row)
    return row


def extract_graph_two_stage(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
) -> tuple[list[ExtractedEntity], list[ExtractedRelation]]:
    """WeKnora two-stage extraction: entities -> relationships with PMI+Strength weights."""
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

    stored_by_title: dict[str, KgEntity] = {}
    for ent in entities:
        stored_by_title[ent.title] = _upsert_entity(
            session,
            knowledge_base_id=knowledge_base_id,
            name=ent.title,
            entity_type=ent.entity_type,
            chunk_id=chunk_id,
            description=ent.description,
        )

    if len(entities) < 2:
        session.flush()
        return entities, []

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
        valid_titles=set(stored_by_title),
    )

    for rel in relations:
        src_ent = stored_by_title[rel.source]
        dst_ent = stored_by_title[rel.target]
        # Approximate PMI boost from co-occurrence chunk counts, weighted with LLM strength.
        p_a = max(1, len(src_ent.source_chunk_ids or []))
        p_b = max(1, len(dst_ent.source_chunk_ids or []))
        pmi_score = max(1.0, min(10.0, 5.0 + math.log2(1.0 + 1.0 / (p_a * p_b))))
        weight = round(PMI_WEIGHT * pmi_score + STRENGTH_WEIGHT * rel.strength, 4)
        _upsert_relation(
            session,
            knowledge_base_id=knowledge_base_id,
            source_entity_id=src_ent.id,
            target_entity_id=dst_ent.id,
            relation_type=rel.description,
            weight=weight,
            chunk_id=chunk_id,
        )

    session.flush()
    return entities, relations


def extract_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
    chunk_limit: int = 100,
) -> dict[str, int]:
    """Extract entities and relations for leaf/child chunks of one KB source."""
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
) -> dict[str, int]:
    """Retract entities and relations exclusively backed by chunks of one source."""
    if session.get_bind() is None:
        return {"deleted_entities": 0, "deleted_relations": 0}
    insp = inspect(session.connection())
    if not insp.has_table("kg_entity") or not insp.has_table("kg_relation"):
        return {"deleted_entities": 0, "deleted_relations": 0}
    chunk_ids = set(
        session.scalars(
            select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id)
        ).all()
    )
    if not chunk_ids:
        return {"deleted_entities": 0, "deleted_relations": 0}

    rels_deleted = 0
    rels = list(
        session.scalars(
            select(KgRelation).where(
                KgRelation.knowledge_base_id == knowledge_base_id,
                KgRelation.source_chunk_id.in_(chunk_ids),
            )
        ).all()
    )
    for rel in rels:
        session.delete(rel)
        rels_deleted += 1
    session.flush()

    referenced_entity_ids = set(
        session.scalars(
            select(KgRelation.source_entity_id).where(
                KgRelation.knowledge_base_id == knowledge_base_id
            )
        ).all()
    ) | set(
        session.scalars(
            select(KgRelation.target_entity_id).where(
                KgRelation.knowledge_base_id == knowledge_base_id
            )
        ).all()
    )

    entities_deleted = 0
    entities = list(
        session.scalars(
            select(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    for ent in entities:
        current_cids = list(ent.source_chunk_ids or [])
        kept_cids = [cid for cid in current_cids if cid not in chunk_ids]
        if len(kept_cids) == len(current_cids):
            continue
        ent.source_chunk_ids = kept_cids
        if not kept_cids and ent.id not in referenced_entity_ids:
            session.delete(ent)
            entities_deleted += 1

    session.flush()
    return {"deleted_entities": entities_deleted, "deleted_relations": rels_deleted}


def rebuild_kb_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
) -> dict[str, int]:
    """Clear and rebuild all entities/relations across ready sources of a KB."""
    session.execute(delete(KgRelation).where(KgRelation.knowledge_base_id == knowledge_base_id))
    session.execute(delete(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id))
    session.flush()

    source_ids = list(
        session.scalars(
            select(KnowledgeSource.id).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    totals = {"sources_processed": 0, "chunks_processed": 0, "entities": 0, "relations": 0}
    for sid in source_ids:
        res = extract_source_graph(
            session,
            knowledge_base_id=knowledge_base_id,
            source_id=sid,
            invoke_fn=invoke_fn,
            entity_types=entity_types,
        )
        totals["sources_processed"] += 1
        totals["chunks_processed"] += res["chunks_processed"]
        totals["entities"] += res["entities_extracted"]
        totals["relations"] += res["relations_extracted"]
    session.flush()
    return totals
