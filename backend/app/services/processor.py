"""文档切分流水线：抽取文本 → 两级切分（父块/子块）→ 写入 document_chunk。

注意：这里只负责「切分落库」，不向量化、不置 ready。
ready（= 切分 + 向量化完成）由 vector_store.index_document 置位。
"""

import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.chunker import (
    ParentChunk,
    chunk_blocks,
    chunk_parent_child,
    serialize_bbox,
)
from backend.app.services.extractor import extract_blocks, extract_text
from backend.app.services.layout_grouping import group_blocks
from backend.app.services.pdfchain_adapter import elements_to_blocks, load_document_data
from backend.db.models import (
    ChunkRole,
    DocumentChunk,
    DocumentStatus,
    TechnicalDocument,
    new_id,
)


class ProcessError(Exception):
    """切分失败（文件缺失 / 抽取为空 / 切分为空）。"""


class DocumentBusyError(Exception):
    """Another worker owns this document; retry without changing its status."""


_local_locks: dict[str, Lock] = {}
_local_guard = Lock()


@contextmanager
def document_lock(session: Session, document_id: str) -> Iterator[None]:
    """MySQL connection-scoped mutex survives checkpoint commits and worker death.

    SQLite uses a process mutex for isolated tests only. Production concurrency requires
    MySQL GET_LOCK; all processing entry points cooperate with this mutex.
    """
    key = f"ingest:{document_id}"
    if session.info.get(key):
        yield
        return
    bind = session.get_bind()
    if bind.dialect.name == "mysql":
        engine = bind if isinstance(bind, Engine) else bind.engine
        with engine.connect() as connection:
            acquired = connection.scalar(text("SELECT GET_LOCK(:key, 0)"), {"key": key})
            if acquired != 1:
                raise DocumentBusyError(document_id)
            session.info[key] = True
            try:
                yield
            finally:
                session.info.pop(key, None)
                try:
                    connection.execute(text("SELECT RELEASE_LOCK(:key)"), {"key": key})
                except Exception:
                    connection.invalidate()  # Closing the physical connection releases its lock.
                    logging.getLogger(__name__).warning("Failed to release ingestion lock")
    else:
        with _local_guard:
            lock = _local_locks.setdefault(key, Lock())
        if not lock.acquire(blocking=False):
            raise DocumentBusyError(document_id)
        session.info[key] = True
        try:
            yield
        finally:
            session.info.pop(key, None)
            lock.release()


def _fingerprint(path: Path, ext: str, settings: Settings) -> str:
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    configuration = [
        "layout-v2",
        ext,
        settings.parent_chunk_size,
        settings.parent_chunk_overlap,
        settings.child_chunk_size,
        settings.child_chunk_overlap,
        settings.embedding_model,
        settings.embedding_dim,
        settings.embedding_base_url,
        settings.milvus_uri,
        settings.milvus_collection,
    ]
    if settings.layout_grouping_enabled:
        configuration.append("same-page-grouping-v1")
    if settings.pdfchain_enabled:
        configuration.append("pdfchain-v1")
    return hashlib.sha256((digest + json.dumps(configuration)).encode()).hexdigest()


def clear_chunks(session: Session, document_id: str) -> None:
    """删除某文档的全部 chunk（父块+子块，重处理前、软删除时调用）。"""
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))


def _chunk_document(stored_path: Path, ext: str, settings: Settings) -> list[ParentChunk]:
    """按类型选择切分路径：PDF 走版面块感知，其余类型走纯文本；两者都保留兜底。

    PDF：优先 extract_blocks + chunk_blocks（保留 page/bbox/block_type）；
    若版面块抽取为空（扫描件/异常/无块），回退 extract_text + chunk_parent_child（来源为空）。
    其它类型：extract_text + chunk_parent_child（来源为空）。
    """
    if ext == "pdf":
        # pdfchain：unstructured hi_res 重解析链（OCR+版面+表格），可选、默认关闭。
        if settings.pdfchain_enabled:
            try:
                data = load_document_data(stored_path, settings.pdfchain_json_dir)
                blocks = elements_to_blocks(list(data.elements))
            except ImportError as exc:
                logging.getLogger(__name__).warning(
                    "pdfchain 依赖缺失，回退 PyMuPDF 路径: %s", exc
                )
                blocks = []
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "pdfchain 解析失败，回退 PyMuPDF 路径: %s", exc
                )
                blocks = []
            if blocks:
                parents = chunk_blocks(
                    blocks,
                    parent_size=settings.parent_chunk_size,
                    parent_overlap=settings.parent_chunk_overlap,
                    child_size=settings.child_chunk_size,
                    child_overlap=settings.child_chunk_overlap,
                )
                if any(parent.children for parent in parents):
                    return parents

        try:
            blocks = extract_blocks(stored_path, ext)
        except Exception:
            blocks = []  # A layout parser failure must still allow the text parser.
        if blocks:
            blocks = group_blocks(
                blocks,
                enabled=settings.layout_grouping_enabled,
                max_chars=settings.parent_chunk_size,
            )
            parents = chunk_blocks(
                blocks,
                parent_size=settings.parent_chunk_size,
                parent_overlap=settings.parent_chunk_overlap,
                child_size=settings.child_chunk_size,
                child_overlap=settings.child_chunk_overlap,
            )
            if any(parent.children for parent in parents):
                return parents
        # 兜底：版面块抽取为空（扫描件/异常/无块），回退纯文本
        text = extract_text(stored_path, ext).strip()
        if not text:
            raise ProcessError("无可抽取文本：不支持 OCR/纯图片 PDF 或旧版 .doc")
        return chunk_parent_child(
            text,
            parent_size=settings.parent_chunk_size,
            parent_overlap=settings.parent_chunk_overlap,
            child_size=settings.child_chunk_size,
            child_overlap=settings.child_chunk_overlap,
        )

    text = extract_text(stored_path, ext).strip()
    if not text:
        raise ProcessError("无可抽取文本：不支持 OCR/纯图片 PDF 或旧版 .doc")
    return chunk_parent_child(
        text,
        parent_size=settings.parent_chunk_size,
        parent_overlap=settings.parent_chunk_overlap,
        child_size=settings.child_chunk_size,
        child_overlap=settings.child_chunk_overlap,
    )


def process_document(
    session: Session,
    document: TechnicalDocument,
    *,
    settings: Settings | None = None,
) -> TechnicalDocument:
    with document_lock(session, document.id):
        session.refresh(document)
        return _process_document(session, document, settings=settings)


def _process_document(
    session: Session,
    document: TechnicalDocument,
    *,
    settings: Settings | None = None,
) -> TechnicalDocument:
    """抽取 → 两级切分 → 写父块行 + 子块行 → 更新 chunk_count=子块数（不置 ready）。

    父子块关系通过 DocumentChunk.chunk_role（parent/child）+ parent_id 表达：
    - 父块（chunk_role=parent）只存 MySQL，用于检索命中后按预算展开上下文；
    - 子块（chunk_role=child）存 MySQL 并进入 Milvus，是双路召回的最小单元。
    """
    settings = settings or get_settings()
    if document.deleted_at is not None:
        raise ProcessError("文档已删除")
    if document.structured_bundle_digest is not None:
        raise ProcessError("此文档使用结构化入库；请使用原结构化导入命令重处理")
    stored_path = Path(document.stored_path)
    if not stored_path.exists():
        raise ProcessError(f"源文件不存在: {stored_path}")

    # 从上传文件名中提取规范化（小写、不含点）的扩展名
    ext = Path(document.filename).suffix.removeprefix(".").lower()
    fingerprint = _fingerprint(stored_path, ext, settings)
    if document.processing_fingerprint == fingerprint and document.chunk_count:
        count = len(
            session.scalars(
                select(DocumentChunk.id).where(
                    DocumentChunk.document_id == document.id,
                    DocumentChunk.chunk_role == ChunkRole.child,
                )
            ).all()
        )
        if count == document.chunk_count:
            return document  # Retry keeps the same child IDs and durable batch checkpoint.
    # Hide the old generation before replacing chunks. Reindexing has downtime.
    was_ready = document.status == DocumentStatus.ready
    document.status = DocumentStatus.pending
    document.error_message = None
    session.commit()
    try:
        parents = _chunk_document(stored_path, ext, settings)
    except ProcessError:
        raise
    except Exception as exc:
        raise ProcessError("文档解析失败") from exc
    if not parents:
        raise ProcessError("切分结果为空")

    session.refresh(document)
    if document.deleted_at is not None:
        raise ProcessError("文档已删除")
    _replace_chunks(session, document, parents, fingerprint, bump_version=was_ready)
    return document


def _replace_chunks(
    session: Session,
    document: TechnicalDocument,
    parents: list[ParentChunk],
    fingerprint: str,
    *,
    bump_version: bool,
    deterministic: bool = False,
) -> None:
    if not parents or not any(parent.children for parent in parents):
        raise ProcessError("无可向量化的子块")

    def row_id(role: str, seq: int) -> str:
        if not deterministic:
            return new_id()
        return str(uuid5(NAMESPACE_URL, f"rag:{document.id}:{fingerprint}:{role}:{seq}"))

    def relation_fields(metadata: dict | None) -> dict:
        if not metadata or metadata.get("rule_version") != "structured-v2":
            return {}
        return {key: metadata.get(key) for key in ("section_key", "doc_order", "atom_id")}

    clear_chunks(session, document.id)
    child_total = 0
    for parent in parents:
        parent_row_id = row_id("parent", parent.seq)
        session.add(
            DocumentChunk(
                id=parent_row_id,
                document_id=document.id,
                seq=parent.seq,
                content=parent.content,
                token_count=parent.token_count,
                chunk_role=ChunkRole.parent,
                parent_id=None,
                block_type=parent.block_type,
                page=parent.page,
                bbox=serialize_bbox(parent.bbox),
                anchor_id=parent.anchor_id,
                source_metadata=parent.source_metadata,
                **relation_fields(parent.source_metadata),
            )
        )
        for child in parent.children:
            session.add(
                DocumentChunk(
                    id=row_id("child", child.seq),
                    document_id=document.id,
                    seq=child.seq,
                    content=child.content,
                    token_count=child.token_count,
                    chunk_role=ChunkRole.child,
                    parent_id=parent_row_id,
                    block_type=child.block_type,
                    page=child.page,
                    bbox=serialize_bbox(child.bbox),
                    anchor_id=child.anchor_id,
                    source_metadata=child.source_metadata,
                    **relation_fields(child.source_metadata),
                )
            )
        child_total += len(parent.children)

    document.processing_fingerprint = fingerprint
    document.indexed_chunk_count = 0
    if bump_version:
        document.index_version += 1
    document.chunk_count = child_total  # 语义：子块数（= Milvus 行数）
    document.error_message = None
    # 不置 ready、不动 status —— 向量化完成后再置 ready。
    session.commit()
    session.refresh(document)


def process_document_by_id(session: Session, document_id: str) -> TechnicalDocument:
    """按 id 切分（供 API/脚本复用）；失败置 failed 并重抛 ProcessError。"""

    document = session.get(TechnicalDocument, document_id)
    # 判断文件是否存在
    if document is None or document.deleted_at is not None:
        raise ProcessError(f"文档 {document_id} 不存在或已删除")
    # 切分
    with document_lock(session, document_id):
        return _process_by_id_locked(session, document)


def _process_by_id_locked(session: Session, document: TechnicalDocument) -> TechnicalDocument:
    document_id = document.id
    session.refresh(document)
    if document.structured_bundle_digest is not None:
        raise ProcessError("此文档使用结构化入库；请使用原结构化导入命令重处理")
    try:
        return process_document(session, document)
    except Exception as exc:
        session.rollback()
        doc = session.get(TechnicalDocument, document_id)
        if doc is not None:
            doc.status = DocumentStatus.failed
            doc.error_message = str(exc)[:1000]
            session.commit()
        if isinstance(exc, ProcessError):
            raise
        raise ProcessError(str(exc)) from exc
