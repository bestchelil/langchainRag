from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.schema import DocumentOut
from backend.app.services.documents_service import save_upload
from backend.db.models import PolicyDocument
from backend.db.session import get_db

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/", response_model=DocumentOut)
async def upload_document(
    file: UploadFile = File(...),
    topic: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    session: Session = Depends(get_db),
):
    try:
        return await save_upload(session, file, topic, effective_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("", response_model=list[DocumentOut])
async def list_documents(session: Session = Depends(get_db)):
    return list(
        session.scalars(
            select(PolicyDocument).order_by(PolicyDocument.created_at.desc())
        ).all()
    )
