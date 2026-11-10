"""文档切分流水线：抽取文本 → 两级切分（父块/子块）→ 写入 document_chunk。

注意：这里只负责「切分落库」，不向量化、不置 ready。
ready（= 切分 + 向量化完成）由 vector_store.index_document 置位。
"""

from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.chunker import chunk_parent_child
from backend.app.services.extractor import extract_text
from backend.db.models import (
    ChunkRole,
    DocumentChunk,
    DocumentStatus,
    PolicyDocument,
    new_id,
)


class ProcessError(Exception):
    """切分失败（文件缺失 / 抽取为空 / 切分为空）。"""


def clear_chunks(session: Session, document_id: str) -> None:
    """删除某文档的全部 chunk（父块+子块，重处理前、软删除时调用）。"""
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))


def process_document(
    session: Session,
    document: PolicyDocument,
    *,
    settings: Settings | None = None,
) -> PolicyDocument:
    """抽取 → 两级切分 → 写父块行 + 子块行 → 更新 chunk_count=子块数（不置 ready）。

    父子块关系通过 DocumentChunk.chunk_role（parent/child）+ parent_id 表达：
    - 父块（chunk_role=parent）只存 MySQL，用于检索命中后按预算展开上下文；
    - 子块（chunk_role=child）存 MySQL 并进入 Milvus，是双路召回的最小单元。
    """
    settings = settings or get_settings()
    stored_path = Path(document.stored_path)
    if not stored_path.exists():
        raise ProcessError(f"源文件不存在: {stored_path}")

    # 从上传文件名中提取规范化（小写、不含点）的扩展名
    ext = Path(document.filename).suffix.removeprefix(".").lower()
    text = extract_text(stored_path, ext).strip()
    if not text:
        raise ProcessError("抽取文本为空（.doc 或扫描版 PDF 可能无法抽取）")

    parents = chunk_parent_child(
        text,
        parent_size=settings.parent_chunk_size,
        parent_overlap=settings.parent_chunk_overlap,
        child_size=settings.child_chunk_size,
        child_overlap=settings.child_chunk_overlap,
    )
    if not parents:
        raise ProcessError("切分结果为空")

    clear_chunks(session, document.id)
    child_total = 0
    for parent in parents:
        parent_row_id = new_id()
        session.add(
            DocumentChunk(
                id=parent_row_id,
                document_id=document.id,
                seq=parent.seq,
                content=parent.content,
                token_count=parent.token_count,
                chunk_role=ChunkRole.parent,
                parent_id=None,
            )
        )
        for child in parent.children:
            session.add(
                DocumentChunk(
                    id=new_id(),
                    document_id=document.id,
                    seq=child.seq,
                    content=child.content,
                    token_count=child.token_count,
                    chunk_role=ChunkRole.child,
                    parent_id=parent_row_id,
                )
            )
        child_total += len(parent.children)

    document.chunk_count = child_total  # 语义：子块数（= Milvus 行数）
    document.error_message = None
    # 不置 ready、不动 status —— 向量化完成后再置 ready。
    session.commit()
    session.refresh(document)
    return document


def process_document_by_id(session: Session, document_id: str) -> PolicyDocument:
    """按 id 切分（供 API/脚本复用）；失败置 failed 并重抛 ProcessError。"""

    document = session.get(PolicyDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise ProcessError(f"文档 {document_id} 不存在或已删除")
    try:
        return process_document(session, document)
    except Exception as exc:
        session.rollback()
        doc = session.get(PolicyDocument, document_id)
        if doc is not None:
            doc.status = DocumentStatus.failed
            doc.error_message = str(exc)[:1000]
            session.commit()
        if isinstance(exc, ProcessError):
            raise
        raise ProcessError(str(exc)) from exc
