"""文档接口：上传、列表、删除（软删除），并挂载鉴权 + 速率限制 + 审计埋点。"""

import logging
from datetime import date

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, ChunkOut, DocumentOut
from backend.app.security import require_role
from backend.app.services.audit import record_audit
from backend.app.services.documents_service import (
    DocumentNotFound,
    DuplicateFile,
    UploadTooLarge,
    save_upload,
    soft_delete,
)
from backend.app.services.processor import ProcessError, process_document_by_id
from backend.app.services.purge_service import PurgeError, purge_deleted_documents
from backend.app.services.vector_store import VectorIndexError, index_document_by_id
from backend.db.models import (
    DocumentChunk,
    PolicyDocument,
    Role,
    User,
)
from backend.db.session import get_db

logger = logging.getLogger(__name__)  # ← 新增

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", response_model=ApiResponse[DocumentOut])
@limiter.limit("10/minute")  # 上传：每分钟 10 次
def upload_document(
    request: Request,
    file: UploadFile = File(...),
    topic: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    """上传文档：仅 admin / uploader 可操作，成功后写入审计。"""
    try:
        document = save_upload(session, file, topic, effective_date)
    except UploadTooLarge as exc:  # ← 必须在 ValueError 前面（它继承自 ValueError）
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except DuplicateFile as exc:
        raise HTTPException(
            status_code=409, detail=f"文件内容重复，已存在相同文档（id={exc}）"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record_audit(
        session,
        user=current_user,
        action="upload",
        resource_type="policy_document",
        resource_id=document.id,
        detail=document.filename,
        request=request,
    )
    return ApiResponse(data=DocumentOut.model_validate(document))


@router.get("", response_model=ApiResponse[list[DocumentOut]])
@limiter.limit("60/minute")  # 列表：每分钟 60 次
def list_documents(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
):
    """列出未删除的文档，按创建时间倒序，支持分页。"""
    statement = (
        select(PolicyDocument)
        .where(PolicyDocument.deleted_at.is_(None))
        .order_by(PolicyDocument.created_at.desc(), PolicyDocument.id.desc())
        .limit(limit)
        .offset(offset)
    )
    docs = list(session.scalars(statement).all())
    return ApiResponse(data=[DocumentOut.model_validate(d) for d in docs])


@router.post("/purge-deleted", response_model=ApiResponse[dict[str, int]])
@limiter.limit("5/minute")
def purge_deleted_endpoint(
    request: Request,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin)),
):
    """Admin-confirmed manual purge: all tombstones, regardless of age."""
    try:
        deleted_count = purge_deleted_documents(
            session,
            retain_days=None,
            actor=current_user,
            ip=request.client.host if request.client else None,
        )
    except PurgeError as exc:
        logger.exception("手动清扫失败：%s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ApiResponse(data={"deleted_count": deleted_count})


@router.get("/{document_id}", response_model=ApiResponse[DocumentOut])
@limiter.limit("60/minute")
def get_document(
    request: Request,
    document_id: str,
    session: Session = Depends(get_db),
):
    """查看单个文档（前端上传后轮询状态用）。"""
    document = session.get(PolicyDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"文档 {document_id} 不存在")
    return ApiResponse(data=DocumentOut.model_validate(document))


@router.delete("/{document_id}", response_model=ApiResponse[DocumentOut])
@limiter.limit("10/minute")  # 删除：每分钟 10 次
def delete_document(
    request: Request,
    document_id: str,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin)),
):
    """软删除文档：仅 admin 可操作，成功后写入审计。"""
    try:
        document = soft_delete(session, document_id)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    record_audit(
        session,
        user=current_user,
        action="delete",
        resource_type="policy_document",
        resource_id=document_id,
        request=request,
    )

    # 删除是同步操作（分块/Milvus/磁盘清理都在 soft_delete 内完成），无需投递异步任务。

    return ApiResponse(data=DocumentOut.model_validate(document))


@router.post("/{document_id}/process", response_model=ApiResponse[DocumentOut])
@limiter.limit("5/minute")  # 入库含 embedding 调用，限流更严
def process_document_endpoint(
    request: Request,
    document_id: str,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    """入库：切分 → 向量化（Milvus）→ ready。"""
    document = session.get(PolicyDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"文档 {document_id} 不存在")
    try:
        process_document_by_id(session, document_id)  # 1. 切分落库
        document = index_document_by_id(session, document_id)  # 2. 向量化 + ready
    except ProcessError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except VectorIndexError as exc:
        # 文档没问题、依赖（embedding/Milvus）挂了 → 502
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    record_audit(
        session,
        user=current_user,
        action="process",
        resource_type="policy_document",
        resource_id=document.id,
        detail=document.filename,
        request=request,
    )
    return ApiResponse(data=DocumentOut.model_validate(document))


@router.get("/{document_id}/chunks", response_model=ApiResponse[list[ChunkOut]])
@limiter.limit("60/minute")
def list_document_chunks(
    request: Request,
    document_id: str,
    session: Session = Depends(get_db),
):
    """查看某文档的切分结果（验证语义切割用）。"""
    document = session.get(PolicyDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"文档 {document_id} 不存在")
    chunks = list(
        session.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.document_id == document_id)
            .order_by(DocumentChunk.seq)
        ).all()
    )
    return ApiResponse(data=[ChunkOut.model_validate(c) for c in chunks])
