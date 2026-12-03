"""Entity and relation triple extraction into KgEntity / KgRelation."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.graph_models import KgEntity, KgRelation


@dataclass(frozen=True)
class Triple:
    subject: str
    predicate: str
    object: str
    subject_type: str = "concept"
    object_type: str = "concept"


TRIPLE_PROMPT = (
    "从以下技术文档片段中抽取关键实体关系三元组，仅返回 JSON 数组，"
    "每项包含 subject, predicate, object, subject_type, object_type 字段：\n\n{content}"
)


def parse_triples_json(raw: str) -> list[Triple]:
    """Parse strict JSON array (or fenced ```json block) into validated Triple objects."""
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    data = json.loads(text)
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
                subject_type=str(item.get("subject_type", "concept")).strip()[:64] or "concept",
                object_type=str(item.get("object_type", "concept")).strip()[:64] or "concept",
            )
        )
    return triples


def _upsert_entity(
    session: Session,
    *,
    knowledge_base_id: str,
    name: str,
    entity_type: str,
    chunk_id: str,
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
            source_chunk_ids=[chunk_id],
        )
        session.add(entity)
        session.flush()
        return entity

    chunks = list(entity.source_chunk_ids or [])
    if chunk_id not in chunks:
        chunks.append(chunk_id)
        entity.source_chunk_ids = chunks
    return entity


def extract_and_store_triples(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
) -> list[Triple]:
    """Invoke model to extract triples and store them scoped to knowledge_base_id."""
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
