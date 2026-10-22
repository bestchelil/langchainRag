from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.db.models import DocumentStatus, PolicyDocument

ALLOW_EXTENSIONS = {"txt", "pdf", "doc", "docx"}
MAX_TOPIC_LENGTH = 100
MAX_FILENAME_LENGTH = 255


class UploadTooLarge(ValueError):
    """上传的文件超过max_upload_size(MB)"""


def save_upload(
    session: Session,
    file: UploadFile,
    topic: str | None,
    effective_date: date | None,
) -> PolicyDocument:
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

    settings = get_settings()
    limit_bytes = settings.max_upload_size * 1024 * 1024
    if file.size is not None and file.size > limit_bytes:
        raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")

    content = file.file.read()
    if len(content) > limit_bytes:
        raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")

    upload_path = settings.upload_path
    upload_path.mkdir(parents=True, exist_ok=True)
    stored_path = upload_path / f"{uuid4().hex}.{ext}"

    try:
        # 将字节数据 content 写入到 stored_path 所指向的文件中
        stored_path.write_bytes(content)
        document = PolicyDocument(
            filename=file_name,
            stored_path=str(stored_path),
            content_type=file.content_type or "application/octet-stream",
            topic=topic,
            effective_date=effective_date,
            status=DocumentStatus.pending,
            error_message=None,
            chunk_count=0,
            index_version=1,
        )
        session.add(document)
        session.commit()
        session.refresh(document)
    except Exception:
        session.rollback()
        stored_path.unlink(missing_ok=True)
        raise
    return document
