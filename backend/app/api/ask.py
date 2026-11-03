"""RAG 问答接口：召回 + 生成，返回答案与引用来源。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, AskRequest, AskResponse, AskSource
from backend.app.security import require_role
from backend.app.services.audit import record_audit
from backend.app.services.qa_service import QaError, ask_question
from backend.db.models import Role, User
from backend.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ask", tags=["ask"])

@router.post("", response_model=ApiResponse[AskResponse])
@limiter.limit("30/minute")  # 问答含 embedding + 生成，比纯读接口限流更严
async def ask_endpoint(
    request: Request,
    body: AskRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    """语义检索 + 大模型生成回答，附带引用来源；任意登录用户可用。"""
    try:
        answer, sources = await ask_question(
            body.question,
            top_k=body.top_k,
            session=session,
        )
    except QaError as exc:
        logger.exception("问答失败：%s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    record_audit(
        session,
        user=current_user,
        action="ask",
        resource_type="policy_document",
        detail=body.question[:200],
        request=request,
    )

    return ApiResponse(data=AskResponse(answer=answer, sources=[AskSource(**s) for s in sources]))