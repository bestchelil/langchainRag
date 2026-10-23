"""文档切分流水线：抽取文本 → 语义切分 → 写入 document_chunk。

注意：这里只负责「切分落库」，不向量化、不置 ready。
ready（= 切分 + 向量化完成）由 vector_store.index_document 置位。
"""

from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app.services.chunker import chunk_text
from backend.app.services.extractor import extract_text
from backend.db.models import DocumentChunk, DocumentStatus, PolicyDocument


class ProcessError(Exception):
    """切分失败（文件缺失 / 抽取为空 / 切分为空）。"""


def clear_chunks(session: Session, document_id: str) -> None:
    """删除某文档的全部 chunk（重处理前、软删除时调用）。"""
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))


def process_document(
    session: Session,
    document: PolicyDocument,
    *,
    chunk_size: int = 500,
    overlap: int = 50,
) -> PolicyDocument:
    """抽取 → 切分 → 写 document_chunk → 更新 chunk_count（不置 ready）。"""
    stored_path = Path(document.stored_path)
    if not stored_path.exists():
        raise ProcessError(f"源文件不存在: {stored_path}")

    # 从上传文件名中提取规范化（小写、不含点）的扩展名
    ext = Path(document.filename).suffix.removeprefix(".").lower()
    text = extract_text(stored_path, ext).strip()
    if not text:
        raise ProcessError("抽取文本为空（.doc 或扫描版 PDF 可能无法抽取）")

    chunks = chunk_text(text, chunk_size=chunk_size, overlap=overlap)
    if not chunks:
        raise ProcessError("切分结果为空")

    clear_chunks(session, document.id)
    for chunk in chunks:
        session.add(
            DocumentChunk(
                document_id=document.id,
                seq=chunk.seq,
                content=chunk.content,
                token_count=chunk.token_count,
            )
        )

    document.chunk_count = len(chunks)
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
