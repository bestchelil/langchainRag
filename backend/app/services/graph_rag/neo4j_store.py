"""Neo4j + APOC 知识图谱存储适配器（对齐 WeKnora neo4j/repository.go）。

仅在 `NEO4J_ENABLE=true` 时启用：
- 使用 `ENTITY<kb_id_underscored>` 命名空间标签隔离知识库；
- 节点/边同时维护 `chunks` 与 `source_ids` 列表，支持单文档精确撤回与跨文档实体合并；
- `SearchNode` / `search_subgraph` 对齐 WeKnora 排序规则（至少有一条边、精确匹配→短名→字母序、
  种子上限 200、行上限 2000），并回表 SQL 校验 `KnowledgeSource.status == "ready"`；
- `clear_kb_graph` 使用 `apoc.periodic.iterate` 分批并行删边删点并校验失败计数。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource

logger = logging.getLogger(__name__)

GRAPH_SEARCH_MAX_SEED_NODES = 200
GRAPH_SEARCH_MAX_ROWS = 2000
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9_]")


def _label_for_kb(knowledge_base_id: str, prefix: str = "ENTITY") -> str:
    cleaned = _SAFE_LABEL_RE.sub("_", (knowledge_base_id or "").strip().replace("-", "_"))
    if not cleaned:
        raise ValueError("invalid knowledge_base_id for Neo4j label")
    return f"{prefix}{cleaned}"


def _clean_attributes(raw: Any, fallback_desc: str | None = None) -> list[str]:
    attrs: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            txt = str(item or "").strip()
            if txt and txt not in attrs:
                attrs.append(txt[:500])
    if not attrs and fallback_desc:
        txt = fallback_desc.strip()
        if txt:
            attrs.append(txt[:500])
    return attrs


def _check_apoc_batch_record(record: Any) -> None:
    if record is None:
        return
    failed_batches = record.get("failedBatches", 0)
    failed_ops = record.get("failedOperations", 0)
    terminated = record.get("wasTerminated", False)
    if failed_batches != 0 or failed_ops != 0 or terminated:
        raise RuntimeError(
            f"incomplete APOC deletion (failed_batches={failed_batches}, "
            f"failed_operations={failed_ops}, terminated={terminated})"
        )


def build_neo4j_driver(*, uri: str, username: str, password: str) -> Any:
    """按需延迟导入 neo4j 驱动，未安装时抛出清晰提示。"""
    try:
        from neo4j import GraphDatabase  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "NEO4J_ENABLE=true 需要安装 neo4j Python 驱动：pip install 'neo4j>=5.28.0'"
        ) from exc
    driver = GraphDatabase.driver(uri, auth=(username, password))
    driver.verify_connectivity()
    return driver


class Neo4jGraphStore:
    """基于 Neo4j + APOC 的 GraphStore 实现（接口与 MySQLGraphStore 完全一致）。"""

    def __init__(
        self,
        session: Session,
        driver: Any,
        *,
        node_prefix: str = "ENTITY",
    ) -> None:
        self.session = session
        self.driver = driver
        self.node_prefix = node_prefix

    def _label(self, knowledge_base_id: str) -> str:
        return _label_for_kb(knowledge_base_id, prefix=self.node_prefix)

    def _verify_chunks(
        self,
        knowledge_base_id: str,
        chunk_ids: Sequence[str],
    ) -> dict[str, tuple[KnowledgeChunk, str]]:
        unique_ids = list(dict.fromkeys(cid for cid in chunk_ids if cid))
        if not unique_ids:
            return {}
        rows = self.session.execute(
            select(KnowledgeChunk, KnowledgeSource.filename)
            .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
            .where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
                KnowledgeChunk.id.in_(unique_ids),
            )
        ).all()
        return {c.id: (c, fn) for c, fn in rows}

    def save_chunk_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
        chunk_id: str,
        entities: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        label = self._label(knowledge_base_id)
        node_data: list[dict[str, Any]] = []
        seen_names: dict[str, str] = {}
        for item in entities:
            name = str(item.get("title") or item.get("name") or "").strip()[:200]
            if not name:
                continue
            key = name.casefold()
            if key in seen_names:
                continue
            seen_names[key] = name
            etype = str(item.get("entity_type") or item.get("type") or "Concept").strip()[:64]
            desc = str(item.get("description") or "").strip() or None
            attrs = _clean_attributes(item.get("attributes"), desc)
            node_data.append(
                {
                    "name": name,
                    "kb": knowledge_base_id,
                    "entity_type": etype or "Concept",
                    "description": desc or ("; ".join(attrs)[:1000] if attrs else ""),
                    "attributes": attrs,
                    "chunks": [chunk_id],
                    "source_ids": [source_id],
                    "labels": [label],
                }
            )

        if not node_data:
            return {"entities_saved": 0, "relations_saved": 0}

        rel_data: list[dict[str, Any]] = []
        for rel in relations:
            src_raw = str(rel.get("source") or rel.get("node1") or "").strip()
            dst_raw = str(rel.get("target") or rel.get("node2") or "").strip()
            rel_type = (
                str(rel.get("relation_type") or rel.get("relation") or rel.get("description") or "")
                .strip()[:120]
            )
            if (
                not src_raw
                or not dst_raw
                or src_raw.casefold() == dst_raw.casefold()
                or not rel_type
            ):
                continue
            src_name = seen_names.get(src_raw.casefold())
            dst_name = seen_names.get(dst_raw.casefold())
            if not src_name or not dst_name:
                continue
            try:
                weight = float(rel.get("weight") or rel.get("strength") or 5.0)
            except (TypeError, ValueError):
                weight = 5.0
            rel_data.append(
                {
                    "source": src_name,
                    "target": dst_name,
                    "kb": knowledge_base_id,
                    "type": rel_type,
                    "weight": weight,
                    "chunks": [chunk_id],
                    "source_ids": [source_id],
                    "source_labels": [label],
                    "target_labels": [label],
                }
            )

        def _tx_write(tx: Any) -> None:
            node_query = (
                "UNWIND $data AS row "
                "CALL apoc.merge.node(row.labels, {name: row.name, kb: row.kb}, "
                "{entity_type: row.entity_type, description: row.description, "
                "attributes: row.attributes}, {}) YIELD node "
                "SET node.chunks = apoc.coll.union(coalesce(node.chunks, []), row.chunks), "
                "    node.source_ids = apoc.coll.union("
                "        coalesce(node.source_ids, []), row.source_ids), "
                "    node.attributes = apoc.coll.union("
                "        coalesce(node.attributes, []), row.attributes), "
                "    node.description = CASE WHEN coalesce(node.description, '') = '' "
                "         THEN row.description ELSE node.description END "
                "RETURN distinct 'done' AS result"
            )
            tx.run(node_query, {"data": node_data}).consume()
            if rel_data:
                rel_query = (
                    "UNWIND $data AS row "
                    "CALL apoc.merge.node(row.source_labels, "
                    "{name: row.source, kb: row.kb}, {}, {}) "
                    "YIELD node AS source "
                    "CALL apoc.merge.node(row.target_labels, "
                    "{name: row.target, kb: row.kb}, {}, {}) "
                    "YIELD node AS target "
                    "CALL apoc.merge.relationship(source, row.type, {}, "
                    "{weight: row.weight}, target) "
                    "YIELD rel "
                    "SET rel.chunks = apoc.coll.union(coalesce(rel.chunks, []), row.chunks), "
                    "    rel.source_ids = apoc.coll.union("
                    "        coalesce(rel.source_ids, []), row.source_ids), "
                    "    rel.weight = CASE WHEN coalesce(rel.weight, 0) < row.weight "
                    "         THEN row.weight ELSE rel.weight END "
                    "RETURN distinct 'done' AS result"
                )
                tx.run(rel_query, {"data": rel_data}).consume()

        with self.driver.session() as neo_session:
            neo_session.execute_write(_tx_write)
        return {"entities_saved": len(node_data), "relations_saved": len(rel_data)}

    def delete_source_graph(
        self,
        *,
        knowledge_base_id: str,
        source_id: str,
    ) -> dict[str, int]:
        label = self._label(knowledge_base_id)
        src_chunks = list(
            self.session.scalars(
                select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id)
            ).all()
        )

        def _tx_del(tx: Any) -> tuple[int, int]:
            rel_res = tx.run(
                f"MATCH (:`{label}` {{kb: $kb}})-[r]-(:`{label}` {{kb: $kb}}) "
                "WHERE $sid IN coalesce(r.source_ids, []) "
                "SET r.source_ids = [s IN coalesce(r.source_ids, []) WHERE s <> $sid], "
                "    r.chunks = [c IN coalesce(r.chunks, []) WHERE NOT c IN $cids] "
                "WITH r WHERE size(coalesce(r.source_ids, [])) = 0 "
                "DELETE r RETURN count(r) AS deleted_rels",
                {"kb": knowledge_base_id, "sid": source_id, "cids": src_chunks},
            ).single()
            deleted_rels = int(rel_res["deleted_rels"]) if rel_res else 0

            ent_res = tx.run(
                f"MATCH (n:`{label}` {{kb: $kb}}) "
                "WHERE $sid IN coalesce(n.source_ids, []) "
                "SET n.source_ids = [s IN coalesce(n.source_ids, []) WHERE s <> $sid], "
                "    n.chunks = [c IN coalesce(n.chunks, []) WHERE NOT c IN $cids] "
                "WITH n WHERE size(coalesce(n.source_ids, [])) = 0 AND NOT EXISTS { (n)--() } "
                "DETACH DELETE n RETURN count(n) AS deleted_ents",
                {"kb": knowledge_base_id, "sid": source_id, "cids": src_chunks},
            ).single()
            deleted_ents = int(ent_res["deleted_ents"]) if ent_res else 0
            return deleted_ents, deleted_rels

        with self.driver.session() as neo_session:
            del_ents, del_rels = neo_session.execute_write(_tx_del)
        return {"deleted_entities": del_ents, "deleted_relations": del_rels}

    def clear_kb_graph(self, *, knowledge_base_id: str) -> None:
        label = self._label(knowledge_base_id)

        def _tx_clear(tx: Any) -> None:
            del_rels = (
                "CALL apoc.periodic.iterate("
                f"'MATCH (n:`{label}` {{kb: $kb}})-[r]-(m:`{label}` {{kb: $kb}}) RETURN r', "
                "'DELETE r', {batchSize: 1000, parallel: true, params: {kb: $kb}}) "
                "YIELD failedBatches, failedOperations, wasTerminated "
                "RETURN failedBatches, failedOperations, wasTerminated"
            )
            _check_apoc_batch_record(tx.run(del_rels, {"kb": knowledge_base_id}).single())

            del_nodes = (
                "CALL apoc.periodic.iterate("
                f"'MATCH (n:`{label}` {{kb: $kb}}) RETURN n', "
                "'DELETE n', {batchSize: 1000, parallel: true, params: {kb: $kb}}) "
                "YIELD failedBatches, failedOperations, wasTerminated "
                "RETURN failedBatches, failedOperations, wasTerminated"
            )
            _check_apoc_batch_record(tx.run(del_nodes, {"kb": knowledge_base_id}).single())

        with self.driver.session() as neo_session:
            neo_session.execute_write(_tx_clear)

    def _serialize_node(
        self,
        node: Any,
        *,
        degree: int = 0,
        include_chunks: bool = False,
    ) -> dict[str, Any]:
        props = dict(node.items()) if hasattr(node, "items") else dict(getattr(node, "props", {}))
        eid = str(getattr(node, "element_id", "") or props.get("name", ""))
        chunks = [str(c) for c in (props.get("chunks") or []) if c]
        attrs = _clean_attributes(props.get("attributes"), str(props.get("description") or ""))
        out: dict[str, Any] = {
            "id": eid,
            "name": str(props.get("name") or ""),
            "entity_type": str(props.get("entity_type") or "Concept"),
            "description": str(props.get("description") or ("; ".join(attrs) if attrs else "")),
            "attributes": attrs,
            "degree": degree,
            "link_count": degree,
            "source_chunk_count": len(chunks),
        }
        if include_chunks:
            out["source_chunk_ids"] = list(dict.fromkeys(chunks))
        return out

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
        cleaned = [term.strip() for term in query_terms if term and term.strip()]
        meta: dict[str, Any] = {
            "truncated": False,
            "truncation_reasons": [],
            "max_nodes": limit,
            "max_relations": max_relations,
            "max_source_chunks": max_source_chunks,
            "backend": "neo4j",
        }
        if not cleaned or hops < 0 or limit <= 0:
            return {
                "entities": [],
                "relations": [],
                "triples": [],
                "chunk_ids": [],
                "source_chunks": [],
                "meta": meta,
            }
        label = self._label(knowledge_base_id)
        max_seeds = min(GRAPH_SEARCH_MAX_SEED_NODES, max(1, limit))
        max_rows = min(GRAPH_SEARCH_MAX_ROWS, max(1, max_relations))
        hop_depth = max(1, min(3, hops or 1))
        # 对齐 WeKnora graphSearchCypher：要求节点至少有一条关系、精确匹配优先、名称更短优先
        cypher = (
            f"MATCH (n:`{label}` {{kb: $kb}}) "
            "WHERE ANY(t IN $terms WHERE toLower(n.name) CONTAINS toLower(t)) "
            "  AND EXISTS { (n)--() } "
            "WITH n, "
            "     CASE WHEN ANY(t IN $terms WHERE toLower(n.name) = toLower(t)) "
            "          THEN 0 ELSE 1 END AS seed_rank, "
            "     size(n.name) AS name_len, "
            "     n.name AS name "
            "ORDER BY seed_rank, name_len, name, elementId(n) "
            "LIMIT $maxSeeds "
            "WITH collect(n) AS seeds "
            f"UNWIND range(0, size(seeds) - 1) AS idx "
            "WITH seeds[idx] AS n, seeds[0..idx] AS earlier, idx "
            f"MATCH p = (n)-[r*1..{hop_depth}]-(m:`{label}` {{kb: $kb}}) "
            "WHERE NOT m IN earlier "
            "UNWIND relationships(p) AS rel "
            "WITH DISTINCT startNode(rel) AS s, rel, endNode(rel) AS t, idx "
            "ORDER BY idx, coalesce(rel.weight, 0) DESC, elementId(rel) "
            "LIMIT $maxRows "
            "RETURN s, rel, t"
        )
        nodes_by_id: dict[str, dict[str, Any]] = {}
        rels_out: list[dict[str, Any]] = []
        triples_out: list[dict[str, Any]] = []
        seen_rel_ids: set[str] = set()
        raw_chunks: list[str] = []

        def _tx_search(tx: Any) -> list[Any]:
            return list(
                tx.run(
                    cypher,
                    {
                        "kb": knowledge_base_id,
                        "terms": cleaned,
                        "maxSeeds": max_seeds,
                        "maxRows": max_rows,
                    },
                )
            )

        with self.driver.session() as neo_session:
            records = neo_session.execute_read(_tx_search)

        reasons: list[str] = []
        if len(records) >= max_rows:
            reasons.append("max_relations")

        deg: dict[str, int] = {}
        for rec in records:
            s_node, rel, t_node = rec["s"], rec["rel"], rec["t"]
            for nd in (s_node, t_node):
                nid = str(getattr(nd, "element_id", "") or nd["name"])
                if nid not in nodes_by_id and len(nodes_by_id) < limit:
                    serialized = self._serialize_node(nd, include_chunks=True)
                    nodes_by_id[nid] = serialized
                    for cid in serialized.get("source_chunk_ids") or []:
                        if cid not in raw_chunks:
                            raw_chunks.append(cid)
            s_id = str(getattr(s_node, "element_id", "") or s_node["name"])
            t_id = str(getattr(t_node, "element_id", "") or t_node["name"])
            if s_id not in nodes_by_id or t_id not in nodes_by_id:
                if "max_nodes" not in reasons:
                    reasons.append("max_nodes")
                continue
            r_id = str(getattr(rel, "element_id", "") or f"{s_id}-{rel.type}-{t_id}")
            if r_id in seen_rel_ids:
                continue
            seen_rel_ids.add(r_id)
            deg[s_id] = deg.get(s_id, 0) + 1
            deg[t_id] = deg.get(t_id, 0) + 1
            r_props = dict(rel.items()) if hasattr(rel, "items") else {}
            r_chunks = [str(c) for c in (r_props.get("chunks") or []) if c]
            for cid in r_chunks:
                if cid not in raw_chunks:
                    raw_chunks.insert(0, cid)
            weight = float(r_props.get("weight") or 1.0)
            rels_out.append(
                {
                    "id": r_id,
                    "source_entity_id": s_id,
                    "target_entity_id": t_id,
                    "source_name": nodes_by_id[s_id]["name"],
                    "target_name": nodes_by_id[t_id]["name"],
                    "relation_type": str(rel.type),
                    "weight": weight,
                    "source_chunk_ids": r_chunks,
                }
            )
            triples_out.append(
                {
                    "id": r_id,
                    "knowledge_base_id": knowledge_base_id,
                    "source": nodes_by_id[s_id]["name"],
                    "relation": str(rel.type),
                    "target": nodes_by_id[t_id]["name"],
                    "weight": weight,
                    "source_entity_id": s_id,
                    "target_entity_id": t_id,
                    "source_chunk_ids": r_chunks,
                }
            )

        for nid, nd in nodes_by_id.items():
            nd["degree"] = deg.get(nid, 0)
            nd["link_count"] = deg.get(nid, 0)

        if len(raw_chunks) > max_source_chunks:
            raw_chunks = raw_chunks[:max_source_chunks]
            reasons.append("max_source_chunks")
        verified = self._verify_chunks(knowledge_base_id, raw_chunks)
        source_chunks = []
        verified_ids = []
        for cid in raw_chunks:
            if cid in verified:
                ch, fn = verified[cid]
                verified_ids.append(cid)
                source_chunks.append(
                    {
                        "chunk_id": ch.id,
                        "source_id": ch.source_id,
                        "knowledge_base_id": knowledge_base_id,
                        "filename": fn,
                        "page": ch.page,
                        "sequence": ch.sequence,
                        "content": ch.content,
                    }
                )
        meta["truncated"] = bool(reasons)
        meta["truncation_reasons"] = reasons
        return {
            "entities": list(nodes_by_id.values()),
            "relations": rels_out,
            "triples": triples_out,
            "chunk_ids": verified_ids,
            "source_chunks": source_chunks,
            "meta": meta,
        }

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
        del sort_by
        label = self._label(knowledge_base_id)
        cleaned_q = (query or "").strip()

        def _tx_overview(tx: Any) -> tuple[int, int, list[Any], list[Any]]:
            tot_e = int(
                (
                    tx.run(
                        f"MATCH (n:`{label}` {{kb: $kb}}) RETURN count(n) AS c",
                        {"kb": knowledge_base_id},
                    ).single()
                    or {"c": 0}
                )["c"]
            )
            tot_r = int(
                (
                    tx.run(
                        f"MATCH (:`{label}` {{kb: $kb}})-[r]->(:`{label}` {{kb: $kb}}) "
                        "RETURN count(r) AS c",
                        {"kb": knowledge_base_id},
                    ).single()
                    or {"c": 0}
                )["c"]
            )
            where_parts = []
            params: dict[str, Any] = {
                "kb": knowledge_base_id,
                "limit": max(1, min(limit, 300)),
                "maxRels": max(1, min(max_relations, 1000)),
            }
            if cleaned_q:
                where_parts.append("toLower(n.name) CONTAINS toLower($q)")
                params["q"] = cleaned_q
            if source_id:
                where_parts.append("$sid IN coalesce(n.source_ids, [])")
                params["sid"] = source_id
            if not include_isolated:
                where_parts.append("COUNT { (n)--() } > 0")
            where_sql = f"WHERE {' AND '.join(where_parts)} " if where_parts else ""
            nodes = list(
                tx.run(
                    f"MATCH (n:`{label}` {{kb: $kb}}) {where_sql}"
                    "WITH n, COUNT { (n)--() } AS deg "
                    "ORDER BY deg DESC, size(coalesce(n.chunks, [])) DESC, n.name ASC "
                    "LIMIT $limit "
                    "RETURN n, deg",
                    params,
                )
            )
            node_ids = [str(r["n"].element_id) for r in nodes]
            edges: list[Any] = []
            if node_ids:
                edges = list(
                    tx.run(
                        f"MATCH (a:`{label}` {{kb: $kb}})-[r]->(b:`{label}` {{kb: $kb}}) "
                        "WHERE elementId(a) IN $ids AND elementId(b) IN $ids "
                        "RETURN a, r, b "
                        "ORDER BY coalesce(r.weight, 0) DESC "
                        "LIMIT $maxRels",
                        {"kb": knowledge_base_id, "ids": node_ids, "maxRels": params["maxRels"]},
                    )
                )
            return tot_e, tot_r, nodes, edges

        with self.driver.session() as neo_session:
            tot_e, tot_r, node_rows, edge_rows = neo_session.execute_read(_tx_overview)

        entities = [
            self._serialize_node(r["n"], degree=int(r["deg"] or 0))
            for r in node_rows
        ]
        by_id = {e["id"]: e for e in entities}
        relations = []
        for rec in edge_rows:
            sid = str(rec["a"].element_id)
            tid = str(rec["b"].element_id)
            rel = rec["r"]
            r_props = dict(rel.items()) if hasattr(rel, "items") else {}
            if sid in by_id and tid in by_id:
                relations.append(
                    {
                        "id": str(getattr(rel, "element_id", "") or f"{sid}-{rel.type}-{tid}"),
                        "source_entity_id": sid,
                        "target_entity_id": tid,
                        "source_name": by_id[sid]["name"],
                        "target_name": by_id[tid]["name"],
                        "relation_type": str(rel.type),
                        "weight": float(r_props.get("weight") or 1.0),
                    }
                )
        isolated = sum(1 for e in entities if int(e["link_count"] or 0) == 0)
        return {
            "knowledge_base_id": knowledge_base_id,
            "entities": entities,
            "relations": relations,
            "stats": {
                "total_entities": tot_e,
                "total_relations": tot_r,
                "visible_entities": len(entities),
                "visible_relations": len(relations),
                "isolated_count": isolated,
            },
            "meta": {"backend": "neo4j", "mode": "overview"},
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
        label = self._label(knowledge_base_id)
        hop_depth = max(1, min(3, int(hops or 1)))
        limit = max(1, min(200, int(max_nodes)))
        max_r = max(1, min(500, int(max_relations)))

        def _tx_ego(tx: Any) -> list[Any]:
            return list(
                tx.run(
                    f"MATCH (center:`{label}` {{kb: $kb}}) "
                    "WHERE elementId(center) = $eid OR toLower(center.name) = toLower($eid) "
                    f"OPTIONAL MATCH p = (center)-[r*1..{hop_depth}]-(m:`{label}` {{kb: $kb}}) "
                    "WITH center, p "
                    "LIMIT $maxRels "
                    "RETURN center, p",
                    {"kb": knowledge_base_id, "eid": entity_id, "maxRels": max_r},
                )
            )

        with self.driver.session() as neo_session:
            rows = neo_session.execute_read(_tx_ego)

        if not rows:
            return {
                "knowledge_base_id": knowledge_base_id,
                "entities": [],
                "relations": [],
                "source_chunks": [],
                "meta": {"mode": "ego", "center": entity_id, "backend": "neo4j"},
            }
        nodes_by_id: dict[str, dict[str, Any]] = {}
        rels: list[dict[str, Any]] = []
        seen_rel: set[str] = set()
        center_id = str(rows[0]["center"].element_id)
        nodes_by_id[center_id] = self._serialize_node(rows[0]["center"], include_chunks=True)

        for rec in rows:
            path = rec["p"]
            if path is None:
                continue
            for nd in path.nodes:
                nid = str(nd.element_id)
                if nid not in nodes_by_id and len(nodes_by_id) < limit:
                    nodes_by_id[nid] = self._serialize_node(nd, include_chunks=True)
            for rel in path.relationships:
                rid = str(rel.element_id)
                if rid in seen_rel:
                    continue
                sid = str(rel.start_node.element_id)
                tid = str(rel.end_node.element_id)
                if sid not in nodes_by_id or tid not in nodes_by_id:
                    continue
                seen_rel.add(rid)
                r_props = dict(rel.items()) if hasattr(rel, "items") else {}
                rels.append(
                    {
                        "id": rid,
                        "source_entity_id": sid,
                        "target_entity_id": tid,
                        "source_name": nodes_by_id[sid]["name"],
                        "target_name": nodes_by_id[tid]["name"],
                        "relation_type": str(rel.type),
                        "weight": float(r_props.get("weight") or 1.0),
                    }
                )
        deg: dict[str, int] = {}
        for r in rels:
            deg[r["source_entity_id"]] = deg.get(r["source_entity_id"], 0) + 1
            deg[r["target_entity_id"]] = deg.get(r["target_entity_id"], 0) + 1
        for nid, ent in nodes_by_id.items():
            ent["degree"] = deg.get(nid, 0)
            ent["link_count"] = max(ent["link_count"], deg.get(nid, 0))
        return {
            "knowledge_base_id": knowledge_base_id,
            "entities": list(nodes_by_id.values()),
            "relations": rels,
            "source_chunks": [],
            "meta": {"mode": "ego", "center": center_id, "backend": "neo4j"},
        }

    def get_entity_detail(
        self,
        *,
        knowledge_base_id: str,
        entity_id: str,
        max_source_chunks: int = 12,
    ) -> dict[str, Any] | None:
        label = self._label(knowledge_base_id)

        def _tx_detail(tx: Any) -> tuple[Any, list[Any], list[Any]]:
            row = tx.run(
                f"MATCH (n:`{label}` {{kb: $kb}}) "
                "WHERE elementId(n) = $eid OR toLower(n.name) = toLower($eid) "
                "RETURN n, COUNT { (n)--() } AS deg LIMIT 1",
                {"kb": knowledge_base_id, "eid": entity_id},
            ).single()
            if row is None:
                return None, [], []
            node = row["n"]
            nid = str(node.element_id)
            out_rels = list(
                tx.run(
                    f"MATCH (n:`{label}` {{kb: $kb}})-[r]->(m:`{label}` {{kb: $kb}}) "
                    "WHERE elementId(n) = $nid RETURN r, m LIMIT 50",
                    {"kb": knowledge_base_id, "nid": nid},
                )
            )
            in_rels = list(
                tx.run(
                    f"MATCH (m:`{label}` {{kb: $kb}})-[r]->(n:`{label}` {{kb: $kb}}) "
                    "WHERE elementId(n) = $nid RETURN r, m LIMIT 50",
                    {"kb": knowledge_base_id, "nid": nid},
                )
            )
            return row, out_rels, in_rels

        with self.driver.session() as neo_session:
            row, out_rels, in_rels = neo_session.execute_read(_tx_detail)
        if row is None:
            return None
        entity = self._serialize_node(
            row["n"], degree=int(row["deg"] or 0), include_chunks=True
        )
        cids = list(entity.get("source_chunk_ids") or [])[:max_source_chunks]
        verified = self._verify_chunks(knowledge_base_id, cids)
        source_chunks = [
            {
                "chunk_id": ch.id,
                "source_id": ch.source_id,
                "filename": fn,
                "page": ch.page,
                "sequence": ch.sequence,
                "content": ch.content,
            }
            for cid in cids
            if cid in verified
            for ch, fn in [verified[cid]]
        ]
        return {
            "entity": entity,
            "out_relations": [
                {
                    "id": str(rec["r"].element_id),
                    "target_entity_id": str(rec["m"].element_id),
                    "target_name": str(rec["m"]["name"]),
                    "relation_type": str(rec["r"].type),
                    "weight": float(dict(rec["r"].items()).get("weight") or 1.0),
                }
                for rec in out_rels
            ],
            "in_relations": [
                {
                    "id": str(rec["r"].element_id),
                    "source_entity_id": str(rec["m"].element_id),
                    "source_name": str(rec["m"]["name"]),
                    "relation_type": str(rec["r"].type),
                    "weight": float(dict(rec["r"].items()).get("weight") or 1.0),
                }
                for rec in in_rels
            ],
            "source_chunks": source_chunks,
            "meta": {"backend": "neo4j"},
        }
