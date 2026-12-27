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
from sqlalchemy.exc import IntegrityError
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
        self._table_set_cache: set[str] | None = None

    def _has_tables(self, *table_names: str) -> bool:
        if self.session.get_bind() is None:
            return False
        if self._table_set_cache is None:
            # 实例级缓存表清单，避免每条实体/关系 upsert 重复执行 SHOW TABLES
            self._table_set_cache = set(inspect(self.session.connection()).get_table_names())
        return all(name in self._table_set_cache for name in table_names)

    @staticmethod
    def _merge_attributes(
        existing: list[Any] | None,
        incoming: Sequence[str] | None,
    ) -> list[str]:
        merged: list[str] = []
        seen: set[str] = set()
        for src in (existing or [], incoming or []):
            for item in src:
                txt = str(item or "").strip()
                if not txt:
                    continue
                key = txt.casefold()
                if key not in seen:
                    seen.add(key)
                    merged.append(txt[:500])
        return merged

    def _upsert_entity(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        name: str,
        entity_type: str,
        description: str | None = None,
        attributes: Sequence[str] | None = None,
    ) -> KgEntity:
        """:param
        knowledge_base_id: 知识库 ID
        source_id: 来源文档 ID
        chunk_id: 来源切片 ID
        name: 实体名称（唯一约束）
        entity_type: 实体类型（可选，默认为 Concept）
        description: 实体描述（可选）
        attributes: WeKnora 实体属性列表（可选，增量合并去重）
        """
        cleaned_attrs = self._merge_attributes(None, attributes)
        if not cleaned_attrs and description:
            cleaned_attrs = self._merge_attributes(None, [description])
        # 按大小写不敏感匹配已有实体（兼容 MySQL utf8mb4_0900_ai_ci 唯一约束）
        entity = self.session.scalar(
            select(KgEntity).where(
                KgEntity.knowledge_base_id == knowledge_base_id,
                func.lower(KgEntity.name) == name.casefold(),
            )
        )
        if entity is None:
            try:
                with self.session.begin_nested():
                    candidate = KgEntity(
                        knowledge_base_id=knowledge_base_id,
                        name=name,
                        entity_type=entity_type,
                        description=description
                        or ("; ".join(cleaned_attrs)[:1000] if cleaned_attrs else None),
                        attributes=cleaned_attrs or None,
                        source_chunk_ids=[chunk_id],
                    )
                    self.session.add(candidate)
                    self.session.flush()
                    entity = candidate
            except IntegrityError:
                entity = self.session.scalar(
                    select(KgEntity).where(
                        KgEntity.knowledge_base_id == knowledge_base_id,
                        func.lower(KgEntity.name) == name.casefold(),
                    )
                )
                if entity is None:
                    raise
        if entity.source_chunk_ids is None or chunk_id not in entity.source_chunk_ids:
            chunks = list(entity.source_chunk_ids or [])
            if chunk_id not in chunks:
                chunks.append(chunk_id)
                entity.source_chunk_ids = chunks
        if cleaned_attrs:
            entity.attributes = self._merge_attributes(
                getattr(entity, "attributes", None), cleaned_attrs
            )
        if description and not entity.description:
            entity.description = description
        elif not entity.description and getattr(entity, "attributes", None):
            entity.description = "; ".join(str(a) for a in (entity.attributes or []))[:1000]

        # 幂等写入实体-切片索引证据，避免同切片重复抽取触发唯一约束冲突
        if self._has_tables("kg_entity_evidence"):
            exists_ev = self.session.scalar(
                select(KgEntityEvidence.id).where(
                    KgEntityEvidence.entity_id == entity.id,
                    KgEntityEvidence.chunk_id == chunk_id,
                )
            )
            if exists_ev is None:
                try:
                    with self.session.begin_nested():
                        self.session.add(
                            KgEntityEvidence(
                                knowledge_base_id=knowledge_base_id,
                                entity_id=entity.id,
                                source_id=source_id,
                                chunk_id=chunk_id,
                            )
                        )
                        self.session.flush()
                except IntegrityError:
                    pass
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
                try:
                    with self.session.begin_nested():
                        self.session.add(
                            KgRelationEvidence(
                                knowledge_base_id=knowledge_base_id,
                                relation_id=rel_row.id,
                                source_id=source_id,
                                chunk_id=chunk_id,
                            )
                        )
                        self.session.flush()
                except IntegrityError:
                    pass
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
            raw_attrs = item.get("attributes")
            attrs = (
                [str(a).strip() for a in raw_attrs if str(a).strip()]
                if isinstance(raw_attrs, (list, tuple))
                else []
            )
            desc = str(item.get("description") or "").strip() or (
                "; ".join(attrs)[:1000] if attrs else None
            )
            stored_by_name[name.casefold()] = self._upsert_entity(
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                chunk_id=chunk_id,
                name=name,
                entity_type=etype or "Concept",
                description=desc,
                attributes=attrs,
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
            src_name = str(rel.get("source") or rel.get("node1") or "").strip()
            dst_name = str(rel.get("target") or rel.get("node2") or "").strip()
            rel_type = (
                str(rel.get("relation_type") or rel.get("relation") or rel.get("description") or "")
                .strip()[:120]
            )
            if (
                not src_name
                or not dst_name
                or src_name.casefold() == dst_name.casefold()
                or not rel_type
            ):
                continue
            src_ent = stored_by_name.get(src_name.casefold())
            dst_ent = stored_by_name.get(dst_name.casefold())
            if src_ent is None or dst_ent is None or src_ent.id == dst_ent.id:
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
        lowered_terms = {term.casefold() for term in cleaned}
        reasons: list[str] = []
        # 对齐 WeKnora graphSearchCypher 种子排序：优先有关系节点，精确匹配优先 → 名称更短 → 字母序
        max_seed_candidates = min(200, max(limit * 4, limit))
        raw_seeds = list(
            self.session.scalars(
                select(KgEntity)
                .where(KgEntity.knowledge_base_id == knowledge_base_id, or_(*filters))
                .limit(max_seed_candidates)
            ).all()
        )
        connected_ids: set[str] = set()
        if raw_seeds:
            seed_ids = [s.id for s in raw_seeds]
            connected_ids = set(
                self.session.scalars(
                    select(KgRelation.source_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.source_entity_id.in_(seed_ids),
                    )
                ).all()
            ) | set(
                self.session.scalars(
                    select(KgRelation.target_entity_id).where(
                        KgRelation.knowledge_base_id == knowledge_base_id,
                        KgRelation.target_entity_id.in_(seed_ids),
                    )
                ).all()
            )
        def _seed_sort_key(ent: KgEntity) -> tuple[int, int, str]:
            return (
                0 if ent.name.casefold() in lowered_terms else 1,
                len(ent.name),
                ent.name.casefold(),
            )

        ranked_connected = sorted(
            [s for s in raw_seeds if s.id in connected_ids],
            key=_seed_sort_key,
        )
        if ranked_connected:
            seeds = ranked_connected
        else:
            seeds = sorted(raw_seeds, key=_seed_sort_key)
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

    def _global_degrees(self, knowledge_base_id: str) -> dict[str, int]:
        deg: dict[str, int] = {}
        for eid, cnt in self.session.execute(
            select(KgRelation.source_entity_id, func.count(KgRelation.id))
            .where(KgRelation.knowledge_base_id == knowledge_base_id)
            .group_by(KgRelation.source_entity_id)
        ).all():
            deg[eid] = deg.get(eid, 0) + int(cnt or 0)
        for eid, cnt in self.session.execute(
            select(KgRelation.target_entity_id, func.count(KgRelation.id))
            .where(KgRelation.knowledge_base_id == knowledge_base_id)
            .group_by(KgRelation.target_entity_id)
        ).all():
            deg[eid] = deg.get(eid, 0) + int(cnt or 0)
        return deg

    @staticmethod
    def _entity_attrs(entity: KgEntity) -> list[str]:
        raw = getattr(entity, "attributes", None)
        if isinstance(raw, list) and raw:
            return [str(x).strip() for x in raw if str(x).strip()]
        if entity.description:
            return [entity.description.strip()]
        return []

    def get_overview(
        self,
        *,
        knowledge_base_id: str,
        query: str | None = None,
        limit: int = 120,
        max_relations: int = 400,
        include_isolated: bool = True,
        sort_by: str = "degree",
        source_id: str | None = None,
    ) -> dict[str, Any]:
        """返回与前端力导向图谱对齐的总览图谱（默认按全库度数降序返回核心枢纽与高权边）。"""
        if not self._has_tables("kg_entity", "kg_relation"):
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "stats": {
                    "total_entities": 0,
                    "total_relations": 0,
                    "visible_entities": 0,
                    "visible_relations": 0,
                    "isolated_count": 0,
                },
                "meta": {"backend": "mysql", "mode": "overview"},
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
                "stats": {
                    "total_entities": 0,
                    "total_relations": 0,
                    "visible_entities": 0,
                    "visible_relations": 0,
                    "isolated_count": 0,
                },
                "meta": {"backend": "mysql", "mode": "overview"},
            }

        global_deg = self._global_degrees(knowledge_base_id)
        stmt = select(KgEntity).where(KgEntity.knowledge_base_id == knowledge_base_id)
        cleaned_q = (query or "").strip()
        if cleaned_q:
            stmt = stmt.where(KgEntity.name.contains(cleaned_q, autoescape=True))
        if source_id and self._has_tables("kg_entity_evidence"):
            src_ent_ids = select(KgEntityEvidence.entity_id).where(
                KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                KgEntityEvidence.source_id == source_id,
            )
            stmt = stmt.where(KgEntity.id.in_(src_ent_ids))
        all_candidates = list(self.session.scalars(stmt).all())

        chunk_counts: dict[str, int] = {}
        if all_candidates and self._has_tables("kg_entity_evidence"):
            rows = self.session.execute(
                select(KgEntityEvidence.entity_id, func.count(KgEntityEvidence.id))
                .where(KgEntityEvidence.knowledge_base_id == knowledge_base_id)
                .group_by(KgEntityEvidence.entity_id)
            ).all()
            chunk_counts = {eid: int(cnt) for eid, cnt in rows}

        if not include_isolated:
            all_candidates = [e for e in all_candidates if global_deg.get(e.id, 0) > 0]

        capped_limit = max(1, min(limit, 300))
        if sort_by == "name":
            ordered = sorted(all_candidates, key=lambda e: e.name.casefold())
        elif sort_by == "chunks":
            ordered = sorted(
                all_candidates,
                key=lambda e: (
                    chunk_counts.get(e.id, len(e.source_chunk_ids or [])),
                    global_deg.get(e.id, 0),
                    e.name.casefold(),
                ),
                reverse=True,
            )
        else:
            ordered = sorted(
                all_candidates,
                key=lambda e: (
                    -global_deg.get(e.id, 0),
                    -chunk_counts.get(e.id, len(e.source_chunk_ids or [])),
                    e.name.casefold(),
                ),
            )
        entities = ordered[:capped_limit]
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
                    .limit(max(1, min(max_relations, 1000)))
                ).all()
            )

        visible_degree: dict[str, int] = {eid: 0 for eid in entity_ids}
        for rel in edges:
            visible_degree[rel.source_entity_id] = visible_degree.get(rel.source_entity_id, 0) + 1
            visible_degree[rel.target_entity_id] = visible_degree.get(rel.target_entity_id, 0) + 1
        isolated_count = sum(1 for e in entities if global_deg.get(e.id, 0) == 0)

        return {
            "knowledge_base_id": knowledge_base_id,
            "entities": [
                {
                    "id": e.id,
                    "name": e.name,
                    "entity_type": e.entity_type,
                    "description": e.description or "",
                    "attributes": self._entity_attrs(e),
                    "degree": visible_degree.get(e.id, 0),
                    "link_count": global_deg.get(e.id, 0),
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
                "visible_entities": len(entities),
                "visible_relations": len(edges),
                "isolated_count": isolated_count,
            },
            "meta": {"backend": "mysql", "mode": "overview"},
        }

    def get_ego_subgraph(
        self,
        *,
        knowledge_base_id: str,
        entity_id: str,
        hops: int = 1,
        max_nodes: int = 40,
        max_relations: int = 120,
    ) -> dict[str, Any]:
        """以单个实体为中心展开 k-hop Ego 子图（对齐 WeKnora 双击聚焦与 Bloom 展开）。"""
        if not self._has_tables("kg_entity", "kg_relation"):
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "source_chunks": [],
                "meta": {"mode": "ego", "center": entity_id, "backend": "mysql"},
            }
        center = self.session.scalar(
            select(KgEntity).where(
                KgEntity.knowledge_base_id == knowledge_base_id,
                or_(KgEntity.id == entity_id, func.lower(KgEntity.name) == entity_id.casefold()),
            )
        )
        if center is None:
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "source_chunks": [],
                "meta": {"mode": "ego", "center": entity_id, "backend": "mysql"},
            }
        sub = self.search_subgraph(
            knowledge_base_id=knowledge_base_id,
            query_terms=[center.name],
            hops=max(1, min(3, int(hops or 1))),
            limit=max(1, min(200, int(max_nodes))),
            max_relations=max(1, min(500, int(max_relations))),
            max_source_chunks=20,
        )
        global_deg = self._global_degrees(knowledge_base_id)
        ent_by_id = {e["id"]: e for e in sub["entities"]}
        if center.id not in ent_by_id:
            ent_by_id[center.id] = {
                "id": center.id,
                "name": center.name,
                "entity_type": center.entity_type,
                "description": center.description or "",
                "attributes": self._entity_attrs(center),
                "degree": 0,
                "link_count": global_deg.get(center.id, 0),
                "source_chunk_count": len(center.source_chunk_ids or []),
            }
        for eid, ent in ent_by_id.items():
            ent["link_count"] = global_deg.get(eid, ent.get("degree", 0))
            db_ent = self.session.get(KgEntity, eid)
            if db_ent is not None:
                ent["attributes"] = self._entity_attrs(db_ent)
        meta = dict(sub.get("meta") or {})
        meta.update({"mode": "ego", "center": center.id, "backend": "mysql"})
        return {
            "knowledge_base_id": knowledge_base_id,
            "entities": list(ent_by_id.values()),
            "relations": sub["relations"],
            "source_chunks": sub["source_chunks"],
            "meta": meta,
        }

    def get_entity_detail(
        self,
        *,
        knowledge_base_id: str,
        entity_id: str,
        max_source_chunks: int = 12,
    ) -> dict[str, Any] | None:
        """返回单个实体的完整属性、入边/出边及已校验 ready 的原文证据切片（供右侧抽屉展示）。"""
        if not self._has_tables("kg_entity", "kg_relation"):
            return None
        entity = self.session.scalar(
            select(KgEntity).where(
                KgEntity.knowledge_base_id == knowledge_base_id,
                or_(KgEntity.id == entity_id, func.lower(KgEntity.name) == entity_id.casefold()),
            )
        )
        if entity is None:
            return None
        out_rows = list(
            self.session.execute(
                select(KgRelation, KgEntity)
                .join(KgEntity, KgRelation.target_entity_id == KgEntity.id)
                .where(
                    KgRelation.knowledge_base_id == knowledge_base_id,
                    KgRelation.source_entity_id == entity.id,
                )
                .order_by(KgRelation.weight.desc())
                .limit(50)
            ).all()
        )
        in_rows = list(
            self.session.execute(
                select(KgRelation, KgEntity)
                .join(KgEntity, KgRelation.source_entity_id == KgEntity.id)
                .where(
                    KgRelation.knowledge_base_id == knowledge_base_id,
                    KgRelation.target_entity_id == entity.id,
                )
                .order_by(KgRelation.weight.desc())
                .limit(50)
            ).all()
        )
        chunk_ids: list[str] = []
        if self._has_tables("kg_entity_evidence"):
            chunk_ids = list(
                self.session.scalars(
                    select(KgEntityEvidence.chunk_id)
                    .where(
                        KgEntityEvidence.knowledge_base_id == knowledge_base_id,
                        KgEntityEvidence.entity_id == entity.id,
                    )
                    .limit(max_source_chunks)
                ).all()
            )
        if not chunk_ids:
            chunk_ids = list(entity.source_chunk_ids or [])[:max_source_chunks]
        source_chunks: list[dict[str, Any]] = []
        if chunk_ids and self._has_tables("knowledge_chunk", "knowledge_source"):
            rows = self.session.execute(
                select(KnowledgeChunk, KnowledgeSource.filename)
                .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
                .where(
                    KnowledgeSource.knowledge_base_id == knowledge_base_id,
                    KnowledgeSource.status == "ready",
                    KnowledgeChunk.id.in_(chunk_ids),
                )
            ).all()
            by_cid = {c.id: (c, fn) for c, fn in rows}
            for cid in chunk_ids:
                if cid in by_cid:
                    ch, fn = by_cid[cid]
                    source_chunks.append(
                        {
                            "chunk_id": ch.id,
                            "source_id": ch.source_id,
                            "filename": fn,
                            "page": ch.page,
                            "sequence": ch.sequence,
                            "content": ch.content,
                        }
                    )
        total_deg = int(
            self.session.scalar(
                select(func.count(KgRelation.id)).where(
                    KgRelation.knowledge_base_id == knowledge_base_id,
                    or_(
                        KgRelation.source_entity_id == entity.id,
                        KgRelation.target_entity_id == entity.id,
                    ),
                )
            )
            or 0
        )
        return {
            "entity": {
                "id": entity.id,
                "name": entity.name,
                "entity_type": entity.entity_type,
                "description": entity.description or "",
                "attributes": self._entity_attrs(entity),
                "degree": total_deg,
                "link_count": total_deg,
                "source_chunk_count": len(source_chunks) or len(entity.source_chunk_ids or []),
            },
            "out_relations": [
                {
                    "id": rel.id,
                    "target_entity_id": target.id,
                    "target_name": target.name,
                    "relation_type": rel.relation_type,
                    "weight": float(rel.weight or 0.0),
                }
                for rel, target in out_rows
            ],
            "in_relations": [
                {
                    "id": rel.id,
                    "source_entity_id": source.id,
                    "source_name": source.name,
                    "relation_type": rel.relation_type,
                    "weight": float(rel.weight or 0.0),
                }
                for rel, source in in_rows
            ],
            "source_chunks": source_chunks,
            "meta": {"backend": "mysql"},
        }
