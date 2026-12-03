"""知识库问答接口：混合检索后调用 LLM 生成带出处的回答，同时返回召回分块与来源作为事实依据。"""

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
    """语义检索 + LLM 生成回答；返回回答文本、命中分块与父块来源，任意登录用户可用。"""
    try:
        result = await ask_question(
            body.question,
            top_k=body.top_k,
            session=session,
        )
    except QaError as exc:
        raise HTTPException(status_code=502, detail="RETRIEVAL_FAILED") from exc

    # 审计埋点：原样保留（docs/11 Phase 6.3），记录检索行为用于合规追溯
    record_audit(
        session,
        user=current_user,
        action="ask",
        resource_type="technical_document",
        detail=body.question[:200],
        request=request,
    )

    return ApiResponse(
        data=AskResponse(
            answer=result["answer"],
            status=result["status"],
            error_code=result["error_code"],
            clarifications=result.get("clarifications", []),
            gate_action=result.get("gate_action"),
            gate_reason=result.get("gate_reason"),
            sources=[AskSource(**s) for s in result["sources"]],
            context_blocks=[AskContextBlock(**b) for b in result["context_blocks"]],
            context_chars=result["context_chars"],
            budget_chars=result["budget_chars"],
        )
    )
