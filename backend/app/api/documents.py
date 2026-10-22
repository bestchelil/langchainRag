from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.schema import DocumentOut
from backend.app.services.documents_service import UploadTooLarge, save_upload
from backend.db.models import PolicyDocument
from backend.db.session import get_db

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", response_model=DocumentOut)
async def upload_document(
    file: UploadFile = File(...),
    topic: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    session: Session = Depends(get_db),
):
    try:
        return save_upload(session, file, topic, effective_date)
    except UploadTooLarge as exc:  # ← 新增，必须在 ValueError 前面
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("", response_model=list[DocumentOut])
def list_documents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
):
    statement = (
        select(PolicyDocument)
        .order_by(PolicyDocument.created_at.desc(), PolicyDocument.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement).all())
