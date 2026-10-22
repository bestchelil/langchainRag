from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.db.models import DocumentStatus, PolicyDocument

ALLOW_EXTENSIONS = {"txt", "pdf", "doc", "docx"}


async def save_upload(
    session: Session,
    file: UploadFile,
    topic: str | None,
    effective_date: date | None,
) -> PolicyDocument:
    # 校验扩展名
    raw_filename = file.filename
    if not raw_filename:
        raise ValueError("文件名不能为空")

    file_name = Path(raw_filename).name
    ext = Path(file_name).suffix.removeprefix(".").lower()
    if ext not in ALLOW_EXTENSIONS:
        raise ValueError(f"不支持的文件类型: {ext}")

    content = await file.read()
    settings = get_settings()
    if len(content) > settings.max_upload_size * 1024 * 1024:
        raise ValueError(f"文件不能超过 {settings.max_upload_size} MB")

    stored_name = f"{uuid4().hex}.{ext}"
    upload_path = settings.upload_path
    upload_path.mkdir(parents=True, exist_ok=True)
    stored_path = upload_path / stored_name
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
    try:
        session.add(document)
        session.commit()
        session.refresh(document)
    except SQLAlchemyError:
        session.rollback()
        stored_path.unlink(missing_ok=True)
        raise
    return document
