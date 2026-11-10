"""知识库检索接口：仅返回召回分块与来源，不调用 LLM。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, AskContextBlock, AskRequest, AskResponse, AskSource
from backend.app.security import require_role
from backend.app.services.audit import record_audit
from backend.app.services.qa_service import QaError, ask_question
from backend.db.models import Role, User
from backend.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ask", tags=["ask"])


@router.post("", response_model=ApiResponse[AskResponse])
@limiter.limit("30/minute")  # 检索包含 embedding 外部调用，比纯读接口限流更严
async def ask_endpoint(
    request: Request,
    body: AskRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    """语义检索并返回分块、相似度与来源；不生成回答，任意登录用户可用。"""
    try:
        result = await ask_question(
            body.question,
            top_k=body.top_k,
            session=session,
        )
    except QaError as exc:
        logger.exception("知识库召回失败：%s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # 审计埋点：原样保留（docs/11 Phase 6.3），记录检索行为用于合规追溯
    record_audit(
        session,
        user=current_user,
        action="ask",
        resource_type="policy_document",
        detail=body.question[:200],
        request=request,
    )

    return ApiResponse(
        data=AskResponse(
            answer=result["answer"],
            sources=[AskSource(**s) for s in result["sources"]],
            context_blocks=[AskContextBlock(**b) for b in result["context_blocks"]],
            context_chars=result["context_chars"],
            budget_chars=result["budget_chars"],
        )
    )
