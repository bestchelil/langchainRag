"""MySQL / SQLite 知识图谱存储实现（实现 core.ports.GraphStore 协议）。

核心职责：
1. 将实体与关系的多切片证据写入索引化关联表 `kg_entity_evidence` / `kg_relation_evidence`；
2. 基于证据表计算共现 PMI + 语义强度混合权重；
3. 删除或重解析单文档时，走 `(knowledge_base_id, source_id)` 联合索引精确撤回证据与孤立节点/边；
4. 执行受控 k-hop BFS 子图查询与图谱总览聚合，统一输出规范化 `entities` / `relations` 契约。
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import delete, func, inspect, or_, select
from sqlalchemy.orm import Session

from backend.db.graph_models import (
    KgEntity,
    KgEntityEvidence,
    KgRelation,
    KgRelationEvidence,
)
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource

PMI_WEIGHT = 0.6
STRENGTH_WEIGHT = 0.4


class MySQLGraphStore:
    """基于关系型邻接表与证据关联表的 GraphStore 适配器。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _has_tables(self, *table_names: str) -> bool:
        if self.session.get_bind() is None:
            return False
        # 查询当前数据库中已存在的表名，判断所需表是否都存在
        existing = set(inspect(self.session.connection()).get_table_names())
        return all(name in existing for name in table_names)

    def _upsert_entity(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        name: str,
        entity_type: str,
        description: str | None = None,
    ) -> KgEntity:
        """:param
        knowledge_base_id: 知识库 ID
        source_id: 来源文档 ID
        chunk_id: 来源切片 ID
        name: 实体名称（唯一约束）
        entity_type: 实体类型（可选，默认为 Concept）
        description: 实体描述（可选）
        """
        # 获取已存在实体，若不存在则创建新实体并写入 source_chunk_ids
        entity = self.session.scalar(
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
                description=description or None,
                source_chunk_ids=[chunk_id],
            )
            self.session.add(entity)
            self.session.flush()
        else:
            # 去重追加 chunk_id 后，仅在确有新增时才写回 entity.source_chunk_ids
            chunks = list(entity.source_chunk_ids or [])
            if chunk_id not in chunks:
                chunks.append(chunk_id)
                entity.source_chunk_ids = chunks
            if description and not entity.description:
                entity.description = description

        # 幂等写入实体-切片索引证据，避免同切片重复抽取触发唯一约束冲突
        if self._has_tables("kg_entity_evidence"):
            exists_ev = self.session.scalar(
                select(KgEntityEvidence.id).where(
                    KgEntityEvidence.entity_id == entity.id,
                    KgEntityEvidence.chunk_id == chunk_id,
                )
            )
            if exists_ev is None:
                self.session.add(
                    KgEntityEvidence(
                        knowledge_base_id=knowledge_base_id,
                        entity_id=entity.id,
                        source_id=source_id,
                        chunk_id=chunk_id,
                    )
                )
                self.session.flush()
        return entity

    def _upsert_relation(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        source_entity_id: str,
        target_entity_id: str,
        relation_type: str,
        weight: float,
    ) -> KgRelation:
        existing = self.session.scalar(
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
            rel_row = existing
        else:
            rel_row = KgRelation(
                knowledge_base_id=knowledge_base_id,
                source_entity_id=source_entity_id,
                target_entity_id=target_entity_id,
                relation_type=relation_type,
                weight=weight,
                source_chunk_id=chunk_id,
            )
            self.session.add(rel_row)
            self.session.flush()

        # 幂等写入关系-切片索引证据，保留跨文档共现的每一条来源证明
        if self._has_tables("kg_relation_evidence"):
            exists_ev = self.session.scalar(
                select(KgRelationEvidence.id).where(
                    KgRelationEvidence.relation_id == rel_row.id,
                    KgRelationEvidence.chunk_id == chunk_id,
                )
            )
            if exists_ev is None:
                self.session.add(
                    KgRelationEvidence(
                        knowledge_base_id=knowledge_base_id,
                        relation_id=rel_row.id,
                        source_id=source_id,
                        chunk_id=chunk_id,
                    )
                )
                self.session.flush()
        return rel_row

    def save_chunk_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        entities: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        """将单切片抽取的实体与关系连同证据关联落库，并基于证据表计算 PMI 权重。
        :param
        knowledge_base_id: 知识库 ID
        source_id: 来源文档 ID
        chunk_id: 来源切片 ID
        entities: 实体列表，每个实体包含 name / entity_type / description
        relations: 关系列表，每个关系包含 source / target / relation_type / weight / strength
        """

        # 把一批 LLM 抽取出来的原始实体（entities，dict 列表）规范化后，
        # 逐个 upsert 进知识图谱库，并顺手建一张"名字 → 已落库实体对象"的索引表 stored_by_name
        stored_by_name: dict[str, KgEntity] = {}
        for item in entities:
            name = str(item.get("title") or item.get("name") or "").strip()[:200]
            if not name:
                continue
            etype = str(item.get("entity_type") or item.get("type") or "Concept").strip()[:64]
            desc = str(item.get("description") or "").strip() or None
            stored_by_name[name] = self._upsert_entity(
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                chunk_id=chunk_id,
                name=name,
                entity_type=etype or "Concept",
                description=desc,
            )

        if not stored_by_name:
            return {"entities_saved": 0, "relations_saved": 0}

        # 统计每个实体在当前知识库的支撑切片数，用于计算 PMI 权重
        entity_counts: dict[str, int] = {}  # 实体的数量
        if self._has_tables("kg_entity_evidence"):
            ent_ids = [ent.id for ent in stored_by_name.values()]
            # rows 用于保存每个实体的 ID 及其对应的证据数量
            rows = self.session.execute(
                select(KgEntityEvidence.entity_id, func.count(KgEntityEvidence.id))
                .where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                    KgEntityEvidence.entity_id.in_(ent_ids),
                )
                .group_by(KgEntityEvidence.entity_id)
            ).all()
            entity_counts = {eid: int(cnt) for eid, cnt in rows}

        rel_saved = 0  # 记录成功落库的关系数量
        for rel in relations:
            src_name = str(rel.get("source") or "").strip()
            dst_name = str(rel.get("target") or "").strip()
            rel_type = str(rel.get("relation_type") or rel.get("description") or "").strip()[:120]
            if not src_name or not dst_name or src_name == dst_name or not rel_type:
                continue
            src_ent = stored_by_name.get(src_name)
            dst_ent = stored_by_name.get(dst_name)
            if src_ent is None or dst_ent is None:
                continue

            raw_weight = rel.get("weight")

            # 校验 raw_weight 是一个"真正的数值"（int 或 float），且明确排除布尔值 bool
            if isinstance(raw_weight, (int, float)) and not isinstance(raw_weight, bool):
                weight = float(raw_weight)
            else:
                """
                "关系权重降噪"
                用"实体稀有度"给关系加权，压掉高频实体造出的垃圾关系，抬高长尾实体的关系价值；
                再用 strength（语义强度）和 pmi_score（统计稀有度）两路信号加权，互相补盲。
                """
                raw_strength = rel.get("strength", 5.0)
                try:
                    strength = max(1.0, min(10.0, float(raw_strength)))
                except (TypeError, ValueError):
                    strength = 5.0
                p_a = max(1, entity_counts.get(src_ent.id, len(src_ent.source_chunk_ids or [])))
                p_b = max(1, entity_counts.get(dst_ent.id, len(dst_ent.source_chunk_ids or [])))
                pmi_score = max(1.0, min(10.0, 5.0 + math.log2(1.0 + 1.0 / (p_a * p_b))))
                weight = round(PMI_WEIGHT * pmi_score + STRENGTH_WEIGHT * strength, 4)

            self._upsert_relation(
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                chunk_id=chunk_id,
                source_entity_id=src_ent.id,
                target_entity_id=dst_ent.id,
                relation_type=rel_type,
                weight=weight,
            )
            rel_saved += 1

        self.session.flush()
        return {"entities_saved": len(stored_by_name), "relations_saved": rel_saved}

    def delete_source_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
    ) -> dict[str, int]:
        """按 (knowledge_base_id, source_id) 联合索引精准撤回单文档证据，实现零残留清理。"""
        if not self._has_tables("kg_entity", "kg_relation"):
            return {"deleted_entities": 0, "deleted_relations": 0}

        has_evidence_tables = self._has_tables("kg_entity_evidence", "kg_relation_evidence")
        chunk_ids = set(
            self.session.scalars(
                select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id)
            ).all()
        )

        rels_deleted = 0
        affected_rel_ids: set[str] = set()
        affected_ent_ids: set[str] = set()

        if has_evidence_tables:
            affected_rel_ids = set(
                self.session.scalars(
                    select(KgRelationEvidence.relation_id).where(
                        KgRelationEvidence.knowledge_base_id == knowledge_base_id,
                        KgRelationEvidence.source_id == source_id,
                    )
                ).all()
            )
            affected_ent_ids = set(
                self.session.scalars(
                    select(KgEntityEvidence.entity_id).where(
                        KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                        KgEntityEvidence.source_id == source_id,
                    )
                ).all()
            )

            # 1) 剥离关系证据并清理剩余证据为 0 的关系边
            self.session.execute(
                delete(KgRelationEvidence).where(
                    KgRelationEvidence.knowledge_base_id == knowledge_base_id,
                    KgRelationEvidence.source_id == source_id,
                )
            )
            self.session.flush()

            if affected_rel_ids:
                surviving_rel_ids = set(
                    self.session.scalars(
                        select(KgRelationEvidence.relation_id).where(
                            KgRelationEvidence.relation_id.in_(affected_rel_ids)
                        )
                    ).all()
                )
                orphan_rel_ids = affected_rel_ids - surviving_rel_ids
                if orphan_rel_ids:
                    res = self.session.execute(
                        delete(KgRelation).where(
                            KgRelation.knowledge_base_id == knowledge_base_id,
                            KgRelation.id.in_(orphan_rel_ids),
                        )
                    )
                    rels_deleted += int(getattr(res, "rowcount", 0) or 0)
                # 若保留下来的关系的冗余 source_chunk_id 恰好指向被删文档切片，清空或改写为剩余证据
                still_alive_rels = affected_rel_ids & surviving_rel_ids
                if still_alive_rels and chunk_ids:
                    for rel in self.session.scalars(
                        select(KgRelation).where(KgRelation.id.in_(still_alive_rels))
                    ).all():
                        if rel.source_chunk_id in chunk_ids:
                            replacement = self.session.scalar(
                                select(KgRelationEvidence.chunk_id)
                                .where(KgRelationEvidence.relation_id == rel.id)
                                .limit(1)
                            )
                            rel.source_chunk_id = replacement

        # 兼容历史未写入证据表的旧关系行
        if chunk_ids:
            legacy_rels = list(
                self.session.scalars(
                    select(KgRelation).where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.source_chunk_id.in_(chunk_ids),
                    )
                ).all()
            )
            for rel in legacy_rels:
                if has_evidence_tables:
                    still_ev = self.session.scalar(
                        select(KgRelationEvidence.id)
                        .where(KgRelationEvidence.relation_id == rel.id)
                        .limit(1)
                    )
                    if still_ev is not None:
                        continue
                affected_ent_ids.update((rel.source_entity_id, rel.target_entity_id))
                self.session.delete(rel)
                rels_deleted += 1
        self.session.flush()

        # 2) 剥离实体证据并清理“无剩余证据且无任何关联边”的孤立实体
        if has_evidence_tables:
            self.session.execute(
                delete(KgEntityEvidence).where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                    KgEntityEvidence.source_id == source_id,
                )
            )
            self.session.flush()

        entities_deleted = 0
        if has_evidence_tables and affected_ent_ids:
            surviving_ent_ids = set(
                self.session.scalars(
                    select(KgEntityEvidence.entity_id).where(
                        KgEntityEvidence.entity_id.in_(affected_ent_ids)
                    )
                ).all()
            )
            referenced_ent_ids = set(
                self.session.scalars(
                    select(KgRelation.source_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.source_entity_id.in_(affected_ent_ids),
                    )
                ).all()
            ) | set(
                self.session.scalars(
                    select(KgRelation.target_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.target_entity_id.in_(affected_ent_ids),
                    )
                ).all()
            )

            # 对保留实体同步剔除冗余 source_chunk_ids 中的被删切片
            if chunk_ids:
                for ent in self.session.scalars(
                    select(KgEntity).where(KgEntity.id.in_(affected_ent_ids))
                ).all():
                    kept_cids = [c for c in (ent.source_chunk_ids or []) if c not in chunk_ids]
                    if len(kept_cids) != len(ent.source_chunk_ids or []):
                        ent.source_chunk_ids = kept_cids

            orphan_ent_ids = affected_ent_ids - surviving_ent_ids - referenced_ent_ids
            if orphan_ent_ids:
                res = self.session.execute(
                    delete(KgEntity).where(
                        KgEntity.knowledge_base_id == knowledge_base_id,
                        KgEntity.id.in_(orphan_ent_ids),
                    )
                )
                entities_deleted += int(getattr(res, "rowcount", 0) or 0)
        elif chunk_ids and not affected_ent_ids:
            # 仅当不存在任何索引证据记录时，才回退清理历史遗留的 JSON source_chunk_ids
            referenced_all = set(
                self.session.scalars(
                    select(KgRelation.source_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id
                    )
                ).all()
            ) | set(
                self.session.scalars(
                    select(KgRelation.target_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id
                    )
                ).all()
            )
            for ent in self.session.scalars(
                select(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
            ).all():
                current = list(ent.source_chunk_ids or [])
                kept = [cid for cid in current if cid not in chunk_ids]
                if len(kept) == len(current):
                    continue
                ent.source_chunk_ids = kept
                if not kept and ent.id not in referenced_all:
                    self.session.delete(ent)
                    entities_deleted += 1

        self.session.flush()
        return {"deleted_entities": entities_deleted, "deleted_relations": rels_deleted}

    def clear_kb_graph(self, *, knowledge_base_id: str) -> None:
        """清空单个知识库的全部实体、关系与证据关联记录。"""
        if self._has_tables("kg_relation_evidence"):
            self.session.execute(
                delete(KgRelationEvidence).where(
                    KgRelationEvidence.knowledge_base_id == knowledge_base_id
                )
            )
        if self._has_tables("kg_entity_evidence"):
            self.session.execute(
                delete(KgEntityEvidence).where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id
                )
            )
        if self._has_tables("kg_relation"):
            self.session.execute(
                delete(KgRelation).where(KgRelation.knowledge_base_id == knowledge_base_id)
            )
        if self._has_tables("kg_entity"):
            self.session.execute(
                delete(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
            )
        self.session.flush()

    def search_subgraph(
        self,
        *,
        knowledge_base_id: str,
        query_terms: Sequence[str],
        hops: int = 2,
        limit: int = 20,
        max_relations: int = 50,
        max_source_chunks: int = 20,
    ) -> dict[str, Any]:
        """受控 k-hop BFS 子图查询 + 基于证据关联表的权威切片回捞。"""
        cleaned = [term.strip() for term in query_terms if term and term.strip()]
        meta: dict[str, Any] = {
            "truncated": False,
            "truncation_reasons": [],
            "max_nodes": limit,
            "max_relations": max_relations,
            "max_source_chunks": max_source_chunks,
        }
        if (
            not cleaned
            or hops < 0
            or limit <= 0
            or not self._has_tables("kg_entity", "kg_relation")
        ):
            return {
                "entities": [],
                "relations": [],
                "triples": [],
                "chunk_ids": [],
                "source_chunks": [],
                "meta": meta,
            }

        filters = [KgEntity.name.contains(term, autoescape=True) for term in cleaned]
        reasons: list[str] = []
        seeds = list(
            self.session.scalars(
                select(KgEntity)
                .where(KgEntity.knowledge_base_id == knowledge_base_id, or_(*filters))
                .limit(limit + 1)
            ).all()
        )
        if len(seeds) > limit:
            seeds = seeds[:limit]
            reasons.append("max_nodes")
        if not seeds:
            return {
                "entities": [],
                "relations": [],
                "triples": [],
                "chunk_ids": [],
                "source_chunks": [],
                "meta": meta,
            }

        all_entities: dict[str, KgEntity] = {e.id: e for e in seeds}
        all_relations: list[KgRelation] = []
        seen_rel_ids: set[str] = set()
        frontier = deque((e.id, 0) for e in seeds)

        while frontier:
            entity_id, depth = frontier.popleft()
            if depth >= hops:
                continue
            rels = list(
                self.session.scalars(
                    select(KgRelation)
                    .where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        or_(
                            KgRelation.source_entity_id == entity_id,
                            KgRelation.target_entity_id == entity_id,
                        ),
                    )
                    .order_by(KgRelation.weight.desc())
                ).all()
            )
            for rel in rels:
                if rel.id in seen_rel_ids:
                    continue
                seen_rel_ids.add(rel.id)
                if len(all_relations) >= max_relations:
                    if "max_relations" not in reasons:
                        reasons.append("max_relations")
                    break
                endpoints_ok = True
                for neighbor_id in (rel.source_entity_id, rel.target_entity_id):
                    if neighbor_id not in all_entities:
                        if len(all_entities) >= limit:
                            if "max_nodes" not in reasons:
                                reasons.append("max_nodes")
                            endpoints_ok = False
                            continue
                        neighbor = self.session.get(KgEntity, neighbor_id)
                        if neighbor is not None and neighbor.knowledge_base_id == knowledge_base_id:
                            all_entities[neighbor.id] = neighbor
                            frontier.append((neighbor.id, depth + 1))
                        else:
                            endpoints_ok = False
                if endpoints_ok:
                    all_relations.append(rel)

        # 优先通过关系/实体索引证据表收集 chunk_id（并保留顺序与去重）
        has_ev_tables = self._has_tables("kg_entity_evidence", "kg_relation_evidence")
        rel_chunk_map: dict[str, list[str]] = {}
        ent_chunk_map: dict[str, list[str]] = {}

        if has_ev_tables:
            rel_ids = [r.id for r in all_relations]
            if rel_ids:
                for rid, cid in self.session.execute(
                    select(KgRelationEvidence.relation_id, KgRelationEvidence.chunk_id).where(
                        KgRelationEvidence.knowledge_base_id == knowledge_base_id,
                        KgRelationEvidence.relation_id.in_(rel_ids),
                    )
                ).all():
                    rel_chunk_map.setdefault(rid, []).append(cid)

            ent_ids = list(all_entities.keys())
            if ent_ids:
                for eid, cid in self.session.execute(
                    select(KgEntityEvidence.entity_id, KgEntityEvidence.chunk_id).where(
                        KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                        KgEntityEvidence.entity_id.in_(ent_ids),
                    )
                ).all():
                    ent_chunk_map.setdefault(eid, []).append(cid)

        # 回捞候选切片：优先收集关系直接支撑切片，再补充节点支撑切片
        candidate_chunk_ids: list[str] = []
        seen_chunks: set[str] = set()

        for rel in all_relations:
            cids = rel_chunk_map.get(rel.id) or (
                [rel.source_chunk_id] if rel.source_chunk_id else []
            )
            for cid in cids:
                if cid and cid not in seen_chunks:
                    seen_chunks.add(cid)
                    candidate_chunk_ids.append(cid)

        for ent in all_entities.values():
            cids = ent_chunk_map.get(ent.id) or list(ent.source_chunk_ids or [])
            for cid in cids:
                if cid and cid not in seen_chunks:
                    seen_chunks.add(cid)
                    candidate_chunk_ids.append(cid)

        if len(candidate_chunk_ids) > max_source_chunks:
            candidate_chunk_ids = candidate_chunk_ids[:max_source_chunks]
            reasons.append("max_source_chunks")

        source_chunks: list[dict[str, Any]] = []
        verified_chunk_ids: list[str] = []
        has_chunk_table = self._has_tables("knowledge_chunk", "knowledge_source")
        if candidate_chunk_ids and has_chunk_table:
            rows = self.session.execute(
                select(KnowledgeChunk, KnowledgeSource.filename)
                .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
                .where(
                    KnowledgeSource.knowledge_base_id == knowledge_base_id,
                    KnowledgeSource.status == "ready",
                    KnowledgeChunk.id.in_(candidate_chunk_ids),
                )
            ).all()
            by_id = {c.id: (c, fn) for c, fn in rows}
            for cid in candidate_chunk_ids:
                if cid in by_id:
                    chunk, fn = by_id[cid]
                    verified_chunk_ids.append(cid)
                    source_chunks.append(
                        {
                            "chunk_id": chunk.id,
                            "source_id": chunk.source_id,
                            "knowledge_base_id": knowledge_base_id,
                            "filename": fn,
                            "page": chunk.page,
                            "sequence": chunk.sequence,
                            "content": chunk.content,
                        }
                    )

        final_chunk_ids = verified_chunk_ids if has_chunk_table else candidate_chunk_ids
        meta["truncated"] = bool(reasons)
        meta["truncation_reasons"] = reasons

        degree_by_id: dict[str, int] = {eid: 0 for eid in all_entities}
        for rel in all_relations:
            if rel.source_entity_id in degree_by_id:
                degree_by_id[rel.source_entity_id] += 1
            if rel.target_entity_id in degree_by_id:
                degree_by_id[rel.target_entity_id] += 1

        verified_set = set(final_chunk_ids)
        entities_out = []
        for e in all_entities.values():
            cids = ent_chunk_map.get(e.id) or list(e.source_chunk_ids or [])
            entities_out.append(
                {
                    "id": e.id,
                    "name": e.name,
                    "entity_type": e.entity_type,
                    "description": e.description or "",
                    "degree": degree_by_id.get(e.id, 0),
                    "source_chunk_count": len(cids),
                    "source_chunk_ids": list(dict.fromkeys(cids)),
                }
            )

        relations_out = []
        triples_out = []
        for r in sorted(all_relations, key=lambda row: float(row.weight or 0.0), reverse=True):
            src_name = (
                all_entities[r.source_entity_id].name
                if r.source_entity_id in all_entities
                else r.source_entity_id
            )
            dst_name = (
                all_entities[r.target_entity_id].name
                if r.target_entity_id in all_entities
                else r.target_entity_id
            )
            r_cids = rel_chunk_map.get(r.id) or ([r.source_chunk_id] if r.source_chunk_id else [])
            filtered_r_cids = [
                cid for cid in dict.fromkeys(r_cids) if not has_chunk_table or cid in verified_set
            ]
            relations_out.append(
                {
                    "id": r.id,
                    "source_entity_id": r.source_entity_id,
                    "target_entity_id": r.target_entity_id,
                    "source_name": src_name,
                    "target_name": dst_name,
                    "relation_type": r.relation_type,
                    "weight": float(r.weight or 0.0),
                    "source_chunk_ids": filtered_r_cids,
                }
            )
            triples_out.append(
                {
                    "id": r.id,
                    "knowledge_base_id": knowledge_base_id,
                    "source": src_name,
                    "relation": r.relation_type,
                    "target": dst_name,
                    "weight": float(r.weight or 0.0),
                    "source_entity_id": r.source_entity_id,
                    "target_entity_id": r.target_entity_id,
                    "source_chunk_ids": filtered_r_cids,
                }
            )

        return {
            "entities": entities_out,
            "relations": relations_out,
            "triples": triples_out,
            "chunk_ids": final_chunk_ids,
            "source_chunks": source_chunks,
            "meta": meta,
        }

    def get_overview(
        self,
        *,
        knowledge_base_id: str,
        query: str | None = None,
        limit: int = 80,
        max_relations: int = 200,
    ) -> dict[str, Any]:
        """返回与前端 GraphExplorerView 对齐的规范实体与关系总览图谱。"""
        if not self._has_tables("kg_entity", "kg_relation"):
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "stats": {"total_entities": 0, "total_relations": 0},
            }

        total_entities = int(
            self.session.scalar(
                select(func.count())
                .select_from(KgEntity)
                .where(KgEntity.knowledge_base_id == knowledge_base_id)
            )
            or 0
        )
        total_relations = int(
            self.session.scalar(
                select(func.count())
                .select_from(KgRelation)
                .where(KgRelation.knowledge_base_id == knowledge_base_id)
            )
            or 0
        )
        if total_entities == 0:
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "stats": {"total_entities": 0, "total_relations": 0},
            }

        stmt = select(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
        cleaned_q = (query or "").strip()
        if cleaned_q:
            stmt = stmt.where(KgEntity.name.contains(cleaned_q, autoescape=True))
        entities = list(self.session.scalars(stmt.limit(max(1, min(limit, 200)))).all())
        entity_ids = {e.id for e in entities}
        by_id = {e.id: e for e in entities}

        edges: list[KgRelation] = []
        if entity_ids:
            edges = list(
                self.session.scalars(
                    select(KgRelation)
                    .where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.source_entity_id.in_(entity_ids),
                        KgRelation.target_entity_id.in_(entity_ids),
                    )
                    .order_by(KgRelation.weight.desc())
                    .limit(max(1, min(max_relations, 500)))
                ).all()
            )

        degree: dict[str, int] = {eid: 0 for eid in entity_ids}
        for rel in edges:
            degree[rel.source_entity_id] = degree.get(rel.source_entity_id, 0) + 1
            degree[rel.target_entity_id] = degree.get(rel.target_entity_id, 0) + 1

        chunk_counts: dict[str, int] = {}
        if entity_ids and self._has_tables("kg_entity_evidence"):
            rows = self.session.execute(
                select(KgEntityEvidence.entity_id, func.count(KgEntityEvidence.id))
                .where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                    KgEntityEvidence.entity_id.in_(entity_ids),
                )
                .group_by(KgEntityEvidence.entity_id)
            ).all()
            chunk_counts = {eid: int(cnt) for eid, cnt in rows}

        return {
            "knowledge_base_id": knowledge_base_id,
            "entities": [
                {
                    "id": e.id,
                    "name": e.name,
                    "entity_type": e.entity_type,
                    "description": e.description or "",
                    "degree": degree.get(e.id, 0),
                    "source_chunk_count": chunk_counts.get(e.id, len(e.source_chunk_ids or [])),
                }
                for e in entities
            ],
            "relations": [
                {
                    "id": r.id,
                    "source_entity_id": r.source_entity_id,
                    "target_entity_id": r.target_entity_id,
                    "source_name": by_id[r.source_entity_id].name,
                    "target_name": by_id[r.target_entity_id].name,
                    "relation_type": r.relation_type,
                    "weight": float(r.weight or 0.0),
                }
                for r in edges
            ],
            "stats": {
                "total_entities": total_entities,
                "total_relations": total_relations,
            },
        }
