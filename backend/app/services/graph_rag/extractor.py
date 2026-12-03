"""Two-stage entity & relationship extraction ported from WeKnora graph.go."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.graph_models import KgEntity, KgRelation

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
    "[Person, Organization, Location, Product, Event, Date, Work, Concept, "
    "Resource, Category, Operation].\n"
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


def parse_entities_json(raw: str) -> list[ExtractedEntity]:
    """Parse WeKnora entity extraction JSON array, enforcing canonical EntityTypes."""
    data = json.loads(_strip_code_fence(raw))
    if not isinstance(data, list):
        raise ValueError("entity extraction output must be a JSON array")
    entities: list[ExtractedEntity] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()[:200]
        etype = str(item.get("type", "")).strip()
        if not title or etype not in ENTITY_TYPES or title in seen:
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


def extract_graph_two_stage(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
) -> tuple[list[ExtractedEntity], list[ExtractedRelation]]:
    """WeKnora two-stage extraction: entities -> relationships with PMI+Strength weights."""
    if not content.strip():
        return [], []

    entities = parse_entities_json(
        invoke_fn(ENTITY_EXTRACT_PROMPT.format(content=content))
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
        session.add(
            KgRelation(
                knowledge_base_id=knowledge_base_id,
                source_entity_id=src_ent.id,
                target_entity_id=dst_ent.id,
                relation_type=rel.description,
                weight=weight,
                source_chunk_id=chunk_id,
            )
        )

    session.flush()
    return entities, relations
