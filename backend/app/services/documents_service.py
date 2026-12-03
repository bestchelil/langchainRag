"""文档保存与删除：流式落盘、大小/类型校验、软删除。"""

import codecs
import hashlib
import logging
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from backend.app.config import Settings, get_settings
from backend.db.models import DocumentChunk, DocumentStatus, TechnicalDocument

ALLOW_EXTENSIONS = {"txt", "pdf", "docx"}
MAX_TOPIC_LENGTH = 100
CHUNK_SIZE = 1024 * 1024  # 流式落盘时每次读写的字节数（1MB）
MAX_FILENAME_LENGTH = 255

logger = logging.getLogger(__name__)

_MAGIC = {
    "pdf": b"%PDF-",
    "doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",  # OLE2 复合文档（老 .doc）
}

"""
魔数嗅探（Magic Number Sniffing），指的是通过读取文件开头的特定字节，
判断文件的真实类型，而不是单纯依赖文件扩展名。
"""


def _sniff_real_type(stored_path: Path, ext: str) -> bool:
    """校验落盘文件的真实类型是否与扩展名一致（魔数嗅探）。"""
    ext = ext.lower()  # 将字符串小写
    with stored_path.open("rb") as f:
        head = f.read(8)  # 读取前八位
    if ext == "pdf":
        return head.startswith(_MAGIC["pdf"])
    if ext == "doc":
        return head.startswith(_MAGIC["doc"])
    if ext == "docx":  # docx 本质是 zip，必须内含 [Content_Types].xml
        if not head.startswith(b"PK\x03\x04"):
            return False
        try:
            with zipfile.ZipFile(stored_path) as zf:
                return "[Content_Types].xml" in zf.namelist()
        except zipfile.BadZipFile:
            return False
    if ext == "txt":  # txt 无魔数，退化为「能按 UTF-8 解码」，拒绝二进制
        try:
            with stored_path.open("rb") as f:
                data = f.read(4096)
            # 4096 字节窗口可能恰好把多字节 UTF-8 字符拦腰截断（中文每字 3 字节），
            # 用 final=False 的增量解码器容忍"末尾不完整字符"，但仍拒绝真正二进制
            # （中段非法字节照常抛 UnicodeDecodeError）。
            codecs.getincrementaldecoder("utf-8")().decode(data, final=False)
            return True
        except UnicodeDecodeError:
            return False
    return False


class UploadTooLarge(ValueError):
    """上传的文件超过 max_upload_size（MB）。"""


class DocumentNotFound(ValueError):
    """文档不存在或已被删除。"""


class DuplicateFile(Exception):
    """内容哈希已存在（同一文件重复上传）。"""


def save_upload(
    session: Session,
    file: UploadFile,
    topic: str | None,
    effective_date: date | None,
    *,
    settings: Settings | None = None,
    structured_bundle_digest: str | None = None,
    expected_content_hash: str | None = None,
) -> TechnicalDocument:
    """流式保存上传文件并落一条 pending 记录。
    校验：文件名非空/长度、扩展名白名单、topic 长度、文件大小上限。
    :param session: SQLAlchemy 会话
    :param file:    上传文件
    :param topic:   话题
    :param effective_date: 有效日期
    """
    raw_filename = file.filename or ""
    if not raw_filename.strip():
        raise ValueError("文件名不能为空")

    file_name = Path(raw_filename).name
    if len(file_name) > MAX_FILENAME_LENGTH:
        raise ValueError(f"文件名最多 {MAX_FILENAME_LENGTH} 个字符")

    ext = Path(file_name).suffix.removeprefix(".").lower()
    if not ext:
        raise ValueError("文件缺少扩展名，无法识别类型")
    if ext not in ALLOW_EXTENSIONS:
        raise ValueError(f"不支持的文件类型: {ext}")
    if topic is not None:
        topic = topic.strip() or None
    if topic is not None and len(topic) > MAX_TOPIC_LENGTH:
        raise ValueError(f"topic 最多 {MAX_TOPIC_LENGTH} 个字符")

    settings = settings or get_settings()
    limit_bytes = settings.max_upload_size * 1024 * 1024
    if file.size is not None and file.size > limit_bytes:
        raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")

    upload_path = settings.upload_path
    upload_path.mkdir(parents=True, exist_ok=True)
    stored_path = upload_path / f"{uuid4().hex}.{ext}"

    content_hash: str | None = None
    try:
        # 流式写入：边读边写边累计，超过上限立即中断并清理。
        digest = hashlib.sha256()
        written = 0
        with stored_path.open("wb") as out:
            while chunk := file.file.read(CHUNK_SIZE):
                written += len(chunk)
                if written > limit_bytes:
                    raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")
                digest.update(chunk)  # ← 新增：边写边算哈希
                out.write(chunk)
        content_hash = digest.hexdigest()
        if expected_content_hash is not None and content_hash != expected_content_hash:
            raise ValueError("源文件在验证后发生变化")

        # 文件已完整写入并关闭，再校验真实类型
        if not _sniff_real_type(stored_path, ext):
            raise ValueError(f"文件内容与扩展名 {ext} 不符")

        # 添加去重检查
        existing = session.scalar(
            select(TechnicalDocument).where(TechnicalDocument.content_hash == content_hash)
        )
        if existing is not None:
            raise DuplicateFile(existing.id)

        document = TechnicalDocument(
            filename=file_name,
            stored_path=str(stored_path),
            content_type=file.content_type or "application/octet-stream",
            topic=topic,
            effective_date=effective_date,
            status=DocumentStatus.pending,  # 先落 pending，再异步转 ready（DB 是事实源）
            error_message=None,
            chunk_count=0,
            index_version=1,
            content_hash=content_hash,
            structured_bundle_digest=structured_bundle_digest,
        )
        session.add(document)
        session.commit()
        session.refresh(document)
    except IntegrityError:
        session.rollback()
        stored_path.unlink(missing_ok=True)
        if content_hash is not None:
            existing = session.scalar(
                select(TechnicalDocument.id).where(TechnicalDocument.content_hash == content_hash)
            )
            if existing is not None:
                raise DuplicateFile(existing) from None
        raise
    except Exception:
        session.rollback()
        stored_path.unlink(missing_ok=True)
        raise
    return document


def soft_delete(session: Session, document_id: str) -> TechnicalDocument:
    """与处理任务互斥删除，保留墓碑以便清理失败后继续对账。"""
    from backend.app.services.processor import document_lock

    with document_lock(session, document_id):
        return _soft_delete_locked(session, document_id)


def _soft_delete_locked(session: Session, document_id: str) -> TechnicalDocument:
    document = session.get(TechnicalDocument, document_id)
    if document is None:
        raise DocumentNotFound(f"文档 {document_id} 不存在")
    if document.deleted_at is not None:
        return document  # 已删除 → 幂等返回，接口仍是 200（重复删除/网络重试场景）
    document.deleted_at = datetime.now(UTC)
    # 释放唯一索引：删除后同一份文件可以重新上传（新行会用回真实 hash）
    document.content_hash = f"deleted:{document.id}"
    # 1) 清分块表
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
    session.commit()

    # 2) 清 Milvus 向量（best-effort：Milvus 未启动/不可用时不阻断删除，但必须留痕）
    from backend.app.services import vector_store

    try:
        settings = get_settings()
        vector_store.delete_document_vectors(
            vector_store.get_milvus_client(settings.milvus_uri),
            settings.milvus_collection,
            document_id,
        )
    except Exception:
        logger.exception(
            "Milvus 向量清理失败，存在残留风险 document_id=%s collection=%s",
            document_id,
            get_settings().milvus_collection,
        )
    # 3) 清理落盘文件；失败仍保留墓碑，由 purge 再试，不把已提交删除变成 500。
    try:
        Path(document.stored_path).unlink(missing_ok=True)
    except OSError:
        logger.warning("源文件清理失败 document_id=%s", document_id)
    return document
