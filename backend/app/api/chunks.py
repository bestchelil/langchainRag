"""Milvus 分块看板接口：只读总览统计 + 分页浏览（不含向量）。"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, MilvusChunkOut, MilvusChunkStats
from backend.app.services.vector_store import count_chunks, list_chunks
from backend.db.models import DocumentStatus, PolicyDocument
from backend.db.session import get_db

router = APIRouter(prefix="/chunks", tags=["chunks"])


@router.get("/stats", response_model=ApiResponse[MilvusChunkStats])
@limiter.limit("60/minute")
def chunks_stats(
    request: Request,
    session: Session = Depends(get_db),
):
    """Milvus 分块总览：分块总数、集合维度、已向量化文档数。"""
    settings = get_settings()
    try:
        total = count_chunks(settings=settings)
    except Exception as exc:  # Milvus 不可用 / collection 缺失等
        raise HTTPException(status_code=502, detail=f"读取 Milvus 失败：{exc}") from exc

    indexed = (
        session.scalar(
            select(func.count())
            .select_from(PolicyDocument)
            .where(
                PolicyDocument.status == DocumentStatus.ready,
                PolicyDocument.deleted_at.is_(None),
            )
        )
        or 0
    )

    return ApiResponse(
        data=MilvusChunkStats(
            collection=settings.milvus_collection,
            dimension=settings.embedding_dim,
            total_chunks=total,
            indexed_documents=int(indexed),
        )
    )


@router.get("", response_model=ApiResponse[list[MilvusChunkOut]])
@limiter.limit("60/minute")
def list_milvus_chunks(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
):
    """分页浏览 Milvus 中的分块（只读，不返回向量）。"""
    try:
        rows = list_chunks(limit=limit, offset=offset)
    except Exception as exc:  # Milvus 不可用等
        raise HTTPException(status_code=502, detail=f"读取 Milvus 失败：{exc}") from exc

    # 关联 MySQL 补上文档文件名/主题，让看板更易读（文档可能已被删，缺省为 None）。
    doc_ids = {row["document_id"] for row in rows}
    docs: dict[str, PolicyDocument] = {}
    if doc_ids:
        docs = {
            d.id: d
            for d in session.scalars(
                select(PolicyDocument).where(PolicyDocument.id.in_(doc_ids))
            ).all()
        }

    chunks = [
        MilvusChunkOut(
            id=row["id"],
            document_id=row["document_id"],
            seq=row["seq"],
            content=row["content"],
            filename=(docs[row["document_id"]].filename if row["document_id"] in docs else None),
            topic=(docs[row["document_id"]].topic if row["document_id"] in docs else None),
        )
        for row in rows
    ]
    return ApiResponse(data=chunks)
