"""文档接口：上传、列表、删除（软删除），并挂载鉴权 + 速率限制 + 审计埋点。"""

import logging
from datetime import date
from pathlib import Path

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

from backend.app.config import get_settings
from backend.app.rate_limit import limiter
from backend.app.schema import (
    ApiResponse,
    BatchUploadResponse,
    ChunkOut,
    DocumentOut,
    UploadCapabilities,
    UploadItemResult,
)
from backend.app.security import get_current_user, require_role
from backend.app.services.audit import record_audit
from backend.app.services.documents_service import (
    ALLOW_EXTENSIONS,
    DocumentNotFound,
    DuplicateFile,
    UploadTooLarge,
    save_upload,
    soft_delete,
)
from backend.app.services.pipeline import ingest_document_task
from backend.app.services.processor import (
    DocumentBusyError,
    ProcessError,
    document_lock,
    process_document_by_id,
)
from backend.app.services.purge_service import PurgeError, purge_deleted_documents
from backend.app.services.vector_store import VectorIndexError, index_document_by_id
from backend.db.models import (
    DocumentChunk,
    DocumentStatus,
    TechnicalDocument,
    Role,
    User,
)
from backend.db.session import get_db

logger = logging.getLogger(__name__)  # ← 新增

MAX_BATCH_FILES = 20  # 单次批量上传最多文件数


def _display_name(file: UploadFile) -> str:
    """去掉上传文件名的路径部分，作为结果里的展示名。"""
    raw = (file.filename or "").strip()
    return Path(raw).name if raw else "（未命名文件）"


# 私有知识库：所有读取与写入均先认证；写入另按角色授权。
router = APIRouter(
    prefix="/documents", tags=["documents"], dependencies=[Depends(get_current_user)]
)


@router.get("/capabilities", response_model=ApiResponse[UploadCapabilities])
def upload_capabilities():
    """上传限制的权威契约；字节数以 MiB（1024²）换算。"""
    settings = get_settings()
    return ApiResponse(
        data=UploadCapabilities(
            max_upload_size_mb=settings.max_upload_size,
            max_upload_size_bytes=settings.max_upload_size * 1024 * 1024,
            max_batch_files=MAX_BATCH_FILES,
            allowed_extensions=sorted(f".{ext}" for ext in ALLOW_EXTENSIONS),
        )
    )


# 文档上传接口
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
        # 流式上传文件   并保留一份pending记录
        document = save_upload(session, file, topic, effective_date)
    except UploadTooLarge as exc:  # ← 必须在 ValueError 前面（它继承自 ValueError）
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except DuplicateFile as exc:
        raise HTTPException(
            status_code=409, detail=f"文件内容重复，已存在相同文档（id={exc}）"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 提交审计日志
    record_audit(
        session,
        user=current_user,
        action="upload",
        resource_type="technical_document",
        resource_id=document.id,
        detail=document.filename,
        request=request,
    )

    # save_upload 已提交文档，record_audit 也已提交：worker 收到 id 后能查到 DB 行。
    try:
        ingest_document_task.delay(document.id)
    except Exception:
        logger.exception("入库任务投递失败 document_id=%s", document.id)
        session.rollback()
        document.status = DocumentStatus.failed
        document.error_message = (
            "任务队列投递失败：文档已保存，请稍后通过 /process 或按文档 ID 使用批量脚本重试"
        )
        session.commit()
        session.refresh(document)

    return ApiResponse(data=DocumentOut.model_validate(document))


def _save_and_dispatch_one(
    session: Session,
    file: UploadFile,
    topic: str | None,
    effective_date: date | None,
    request: Request,
    current_user: User,
) -> UploadItemResult:
    """保存并投递单个文件。

    任何异常都收敛为逐文件结果，不中断批量。

    :param session: 会话
    :param file: 上传文件
    :param topic: 话题
    :param effective_date: 有效日期
    :param request: 请求
    :param current_user: 当前用户
    :return: 逐文件结果  UploadItemResult  批量上传中单个文件的结果
    """
    filename = _display_name(file)
    try:
        document = save_upload(session, file, topic, effective_date)
    except DuplicateFile as exc:
        return UploadItemResult(
            filename=filename,
            status="duplicate",
            error=f"文件内容重复，已存在相同文档（id={exc}）",
        )

    except UploadTooLarge as exc:
        return UploadItemResult(filename=filename, status="failed", error=str(exc))
    except ValueError as exc:
        return UploadItemResult(filename=filename, status="failed", error=str(exc))
    # 提交日志
    record_audit(
        session,
        user=current_user,
        action="upload",
        resource_type="technical_document",
        resource_id=document.id,
        detail=document.filename,
        request=request,
    )

    # 复用与单文件上传完全一致的入队逻辑：投递失败置 failed，不抛异常。
    try:
        ingest_document_task.delay(document.id)
    except Exception:
        logger.exception("入库任务投递失败 document_id=%s", document.id)
        session.rollback()
        document.status = DocumentStatus.failed
        document.error_message = (
            "任务队列投递失败：文档已保存，请稍后通过 /process 或按文档 ID 使用批量脚本重试"
        )
        session.commit()
        session.refresh(document)

    queued_ok = document.status == DocumentStatus.pending
    return UploadItemResult(
        filename=document.filename,
        status="success" if queued_ok else "failed",
        document=DocumentOut.model_validate(document),
        error=None if queued_ok else document.error_message,
    )


# 多文档上传接口
@router.post("/batch", response_model=ApiResponse[BatchUploadResponse])
@limiter.limit("3/minute")  # 批量上传：每分钟 3 次（一次请求可含多份文件）
def upload_documents_batch(
    request: Request,
    files: list[UploadFile] = File(...),
    topic: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    """批量上传：一次请求多份文件，逐份独立校验/落库/入队，互不影响。"""
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"一次最多上传 {MAX_BATCH_FILES} 份文件，本次收到 {len(files)} 份",
        )
    # 新建结果列表
    results: list[UploadItemResult] = []
    # 初始化成功/失败计数器
    succeeded = 0
    # 初始化失败计数器
    failed = 0

    for file in files:  # files为上传的文件列表
        # 开始尝试投递单个文件
        item = _save_and_dispatch_one(session, file, topic, effective_date, request, current_user)
        results.append(item)
        if item.status == "success":
            succeeded += 1
        else:
            failed += 1

    return ApiResponse(
        data=BatchUploadResponse(
            total=len(files),
            succeeded=succeeded,
            failed=failed,
            results=results,
        )
    )


# 前端的显示现有的未删除文档接口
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
        select(TechnicalDocument)
        .where(TechnicalDocument.deleted_at.is_(None))
        .order_by(TechnicalDocument.created_at.desc(), TechnicalDocument.id.desc())
        .limit(limit)
        .offset(offset)
    )
    docs = list(session.scalars(statement).all())
    return ApiResponse(data=[DocumentOut.model_validate(d) for d in docs])


# 手动清扫接口
@router.post("/purge-deleted", response_model=ApiResponse[dict[str, int]])
@limiter.limit("5/minute")
def purge_deleted_endpoint(
    request: Request,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin)),
):
    """管理员确认的手动清除：所有墓碑（deleted_at），无论年龄."""
    try:
        deleted_count = purge_deleted_documents(
            session,
            retain_days=None,
            actor=current_user,
            ip=request.client.host if request.client else None,
        )
    except PurgeError as exc:
        logger.exception("手动清扫失败：%s", exc)
        raise HTTPException(status_code=502, detail="DOCUMENT_DEPENDENCY_FAILED") from exc
    return ApiResponse(data={"deleted_count": deleted_count})


@router.get("/{document_id}", response_model=ApiResponse[DocumentOut])
@limiter.limit("60/minute")
def get_document(
    request: Request,
    document_id: str,
    session: Session = Depends(get_db),
):
    """查看单个文档（前端上传后轮询状态用）。"""
    document = session.get(TechnicalDocument, document_id)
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
    """软删除文档：仅 admin 可操作，成功后写入审计。
    :param request: 请求
    :param document_id: 文档 ID
    :param session: 会话
    :param current_user: 当前用户
    """
    try:
        document = soft_delete(session, document_id)
    except DocumentBusyError as exc:
        raise HTTPException(status_code=409, detail="DOCUMENT_BUSY") from exc
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 提交审计日志记录
    record_audit(
        session,
        user=current_user,
        action="delete",
        resource_type="technical_document",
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
    # 获取文档数据库中的文档
    document = session.get(TechnicalDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"文档 {document_id} 不存在")
    if not Path(document.stored_path).is_file():
        raise HTTPException(status_code=422, detail="SOURCE_FILE_MISSING")
    try:
        # Keep the same ownership across preparation and publication, including commits.
        with document_lock(session, document_id):
            process_document_by_id(session, document_id)  # 1. 切分落库
            document = index_document_by_id(session, document_id)  # 2. 向量化 + ready
    except DocumentBusyError as exc:
        raise HTTPException(status_code=409, detail="DOCUMENT_BUSY") from exc
    except ProcessError as exc:
        logger.warning("文档处理失败 document_id=%s type=%s", document_id, type(exc).__name__)
        raise HTTPException(status_code=422, detail="DOCUMENT_PROCESSING_FAILED") from exc
    except VectorIndexError as exc:
        # 文档没问题、依赖（embedding/Milvus）挂了 → 502
        raise HTTPException(status_code=502, detail="DOCUMENT_DEPENDENCY_FAILED") from exc

    record_audit(
        session,
        user=current_user,
        action="process",
        resource_type="technical_document",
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
    document = session.get(TechnicalDocument, document_id)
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
