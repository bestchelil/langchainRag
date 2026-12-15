"""Auto-Wiki 索引化证据关联与单文档 O(关联页) 精确标脏服务。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import delete, inspect, select, update
from sqlalchemy.orm import Session

from backend.db.graph_models import KgEntity
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage, WikiPageEvidence


def has_wiki_tables(session: Session) -> bool:
    """检查当前数据库连接是否已迁移创建 Auto-Wiki 核心表。"""
    if session.get_bind() is None:
        return False
    existing = set(inspect(session.connection()).get_table_names())
    return {"wiki_folder", "wiki_page", "wiki_page_revision", "wiki_page_evidence"}.issubset(
        existing
    )


def mark_wiki_stale_for_source(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    purge_evidence: bool = True,
) -> list[str]:
    """按 (knowledge_base_id, source_id) 联合索引精准标脏受影响的 Wiki 页面为 stale。"""
    if not has_wiki_tables(session):
        return []

    affected_page_ids = list(
        dict.fromkeys(
            session.scalars(
                select(WikiPageEvidence.page_id).where(
                    WikiPageEvidence.knowledge_base_id == knowledge_base_id,
                    WikiPageEvidence.source_id == source_id,
                )
            ).all()
        )
    )
    if affected_page_ids:
        session.execute(
            update(WikiPage)
            .where(
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.id.in_(affected_page_ids),
            )
            .values(status="stale")
        )

    if purge_evidence:
        session.execute(
            delete(WikiPageEvidence).where(
                WikiPageEvidence.knowledge_base_id == knowledge_base_id,
                WikiPageEvidence.source_id == source_id,
            )
        )
    session.flush()
    return affected_page_ids


def sync_page_evidence(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
    chunk_ids: Sequence[str],
    entity_id_by_chunk: Mapping[str, str] | None = None,
    default_entity_id: str | None = None,
) -> int:
    """在 SQL 权威校验 ready 来源归属后，幂等重写单个 Wiki 页面的证据关联行。"""
    if not has_wiki_tables(session):
        return 0

    session.execute(
        delete(WikiPageEvidence).where(
            WikiPageEvidence.knowledge_base_id == knowledge_base_id,
            WikiPageEvidence.page_id == page_id,
        )
    )
    unique_cids = list(dict.fromkeys(cid for cid in chunk_ids if cid and cid.strip()))
    if not unique_cids:
        session.flush()
        return 0

    valid_rows = session.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.source_id)
        .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeChunk.id.in_(unique_cids),
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status == "ready",
        )
    ).all()
    valid_map = {cid: sid for cid, sid in valid_rows}

    candidate_eids = set()
    if default_entity_id:
        candidate_eids.add(default_entity_id)
    if entity_id_by_chunk:
        candidate_eids.update(v for v in entity_id_by_chunk.values() if v)
    valid_entity_ids: set[str] = set()
    if candidate_eids:
        valid_entity_ids = set(
            session.scalars(
                select(KgEntity.id).where(
                    KgEntity.knowledge_base_id == knowledge_base_id,
                    KgEntity.id.in_(candidate_eids),
                )
            ).all()
        )

    inserted = 0
    for cid in unique_cids:
        sid = valid_map.get(cid)
        if sid is None:
            continue
        raw_eid = (entity_id_by_chunk or {}).get(cid) or default_entity_id
        eid = raw_eid if raw_eid in valid_entity_ids else None
        session.add(
            WikiPageEvidence(
                knowledge_base_id=knowledge_base_id,
                page_id=page_id,
                source_id=sid,
                chunk_id=cid,
                entity_id=eid,
            )
        )
        inserted += 1
    session.flush()
    return inserted


def load_page_evidence_chunks(
    session: Session,
    *,
    knowledge_base_id: str,
    page_id: str,
) -> list[dict[str, Any]]:
    """联表查询页面引用的已就绪切片原文，供 Wiki 详情页溯源展示。"""
    if not has_wiki_tables(session):
        return []
    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource.filename)
        .join(WikiPageEvidence, WikiPageEvidence.chunk_id == KnowledgeChunk.id)
        .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            WikiPageEvidence.knowledge_base_id == knowledge_base_id,
            WikiPageEvidence.page_id == page_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status == "ready",
        )
        .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
    ).all()
    return [
        {
            "chunk_id": chunk.id,
            "source_id": chunk.source_id,
            "filename": filename,
            "page": chunk.page,
            "content": chunk.content,
        }
        for chunk, filename in rows
    ]


def load_pages_evidence_refs(
    session: Session,
    *,
    page_ids: Sequence[str],
) -> dict[str, tuple[list[str], list[str], list[dict[str, str]]]]:
    """批量加载多个页面的 source_refs / chunk_refs / evidence_refs，避免 N+1 查询。"""
    result: dict[str, tuple[list[str], list[str], list[dict[str, str]]]] = {
        pid: ([], [], []) for pid in page_ids
    }
    if not page_ids or not has_wiki_tables(session):
        return result

    rows = session.execute(
        select(
            WikiPageEvidence.page_id,
            WikiPageEvidence.source_id,
            WikiPageEvidence.chunk_id,
        )
        .where(WikiPageEvidence.page_id.in_(page_ids))
        .order_by(WikiPageEvidence.created_at.asc())
    ).all()
    for pid, sid, cid in rows:
        srcs, chks, refs = result.setdefault(pid, ([], [], []))
        if sid not in srcs:
            srcs.append(sid)
        if cid not in chks:
            chks.append(cid)
        refs.append({"chunk_id": cid, "document_id": sid})
    return result
