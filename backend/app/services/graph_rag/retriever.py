"""Multi-hop BFS subgraph retrieval over KgEntity / KgRelation within one KB."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.db.graph_models import KgEntity, KgRelation


@dataclass(frozen=True)
class GraphSearchResult:
    entities: list[dict]
    relations: list[dict]
    chunk_ids: list[str]


def graph_search(
    session: Session,
    *,
    knowledge_base_id: str,
    query_terms: list[str],
    hops: int = 2,
    limit: int = 20,
) -> GraphSearchResult:
    """Match seed entities by query terms and expand up to `hops` edges within the KB."""
    cleaned = [term.strip() for term in query_terms if term and term.strip()]
    if not cleaned or hops < 0 or limit <= 0:
        return GraphSearchResult(entities=[], relations=[], chunk_ids=[])

    filters = [KgEntity.name.contains(term, autoescape=True) for term in cleaned]
    seeds = list(
        session.scalars(
            select(KgEntity)
            .where(KgEntity.knowledge_base_id == knowledge_base_id, or_(*filters))
            .limit(limit)
        ).all()
    )
    if not seeds:
        return GraphSearchResult(entities=[], relations=[], chunk_ids=[])

    all_entities: dict[str, KgEntity] = {e.id: e for e in seeds}
    all_relations: list[KgRelation] = []
    seen_rel_ids: set[str] = set()
    frontier = deque((e.id, 0) for e in seeds)

    while frontier and len(all_entities) < limit:
        entity_id, depth = frontier.popleft()
        if depth >= hops:
            continue
        rels = list(
            session.scalars(
                select(KgRelation).where(
                    KgRelation.knowledge_base_id == knowledge_base_id,
                    or_(
                        KgRelation.source_entity_id == entity_id,
                        KgRelation.target_entity_id == entity_id,
                    ),
                )
            ).all()
        )
        for rel in rels:
            if rel.id in seen_rel_ids:
                continue
            seen_rel_ids.add(rel.id)
            all_relations.append(rel)
            for neighbor_id in (rel.source_entity_id, rel.target_entity_id):
                if neighbor_id not in all_entities and len(all_entities) < limit:
                    neighbor = session.get(KgEntity, neighbor_id)
                    if neighbor is not None and neighbor.knowledge_base_id == knowledge_base_id:
                        all_entities[neighbor.id] = neighbor
                        frontier.append((neighbor.id, depth + 1))

    chunk_ids: list[str] = []
    seen_chunks: set[str] = set()
    for ent in all_entities.values():
        for cid in ent.source_chunk_ids or []:
            if cid not in seen_chunks:
                seen_chunks.add(cid)
                chunk_ids.append(cid)
    for rel in all_relations:
        if rel.source_chunk_id and rel.source_chunk_id not in seen_chunks:
            seen_chunks.add(rel.source_chunk_id)
            chunk_ids.append(rel.source_chunk_id)

    return GraphSearchResult(
        entities=[
            {
                "id": e.id,
                "name": e.name,
                "entity_type": e.entity_type,
                "description": e.description,
            }
            for e in all_entities.values()
        ],
        relations=[
            {
                "source": all_entities[r.source_entity_id].name
                if r.source_entity_id in all_entities
                else r.source_entity_id,
                "relation": r.relation_type,
                "target": all_entities[r.target_entity_id].name
                if r.target_entity_id in all_entities
                else r.target_entity_id,
            }
            for r in all_relations
        ],
        chunk_ids=chunk_ids,
    )
