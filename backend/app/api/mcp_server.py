"""MCP Server 管理与 JSON-RPC 2.0 协议路由（/api/mcp）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_role
from backend.app.services.mcp import (
    McpAccessError,
    McpAuthError,
    authenticate_mcp_token,
    create_mcp_token,
    handle_mcp_jsonrpc,
)
from backend.db.integration_models import McpApiToken
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
from backend.db.models import Role, User
from backend.db.session import get_db

router = APIRouter(prefix="/mcp", tags=["mcp"])


class CreateMcpTokenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    knowledge_base_ids: list[str] = Field(min_length=1)
    expires_at: datetime | None = None


def _serialize_token(row: McpApiToken) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "token_prefix": row.token_prefix,
        "knowledge_base_ids": list(row.knowledge_base_ids or []),
        "enabled": bool(row.enabled),
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("/tokens", status_code=201)
def create_token_endpoint(
    payload: CreateMcpTokenRequest,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    for kb_id in payload.knowledge_base_ids:
        kb = session.get(KnowledgeBase, kb_id)
        if kb is None:
            raise HTTPException(status_code=404, detail=f"知识库不存在: {kb_id}")
        if kb.tenant_id and user.tenant_id and kb.tenant_id != user.tenant_id:
            raise HTTPException(status_code=403, detail="跨租户绑定知识库被拒绝")
        if user.role != Role.admin:
            member = session.scalar(
                select(KnowledgeBaseMember).where(
                    KnowledgeBaseMember.knowledge_base_id == kb_id,
                    KnowledgeBaseMember.user_id == user.id,
                )
            )
            if member is None or member.role not in {KbRole.owner, KbRole.editor}:
                raise HTTPException(status_code=403, detail=f"无权为知识库 {kb_id} 签发 MCP Token")

    row, raw_token = create_mcp_token(
        session,
        name=payload.name,
        tenant_id=user.tenant_id,
        created_by=user.id,
        knowledge_base_ids=payload.knowledge_base_ids,
        expires_at=payload.expires_at,
    )
    data = _serialize_token(row)
    data["token"] = raw_token  # 仅创建时返回一次明文
    return data


@router.get("/tokens")
def list_tokens_endpoint(
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    stmt = select(McpApiToken)
    if user.tenant_id is not None:
        stmt = stmt.where(McpApiToken.tenant_id == user.tenant_id)
    if user.role != Role.admin:
        stmt = stmt.where(McpApiToken.created_by == user.id)
    rows = session.scalars(stmt.order_by(McpApiToken.created_at.desc())).all()
    return [_serialize_token(r) for r in rows]


@router.delete("/tokens/{token_id}", status_code=204)
def delete_token_endpoint(
    token_id: str,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    row = session.get(McpApiToken, token_id)
    if row is None:
        raise HTTPException(status_code=404, detail="MCP Token 不存在")
    if row.tenant_id and user.tenant_id and row.tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="跨租户访问被拒绝")
    if user.role != Role.admin and row.created_by != user.id:
        raise HTTPException(status_code=403, detail="无权删除他人创建的 MCP Token")
    session.delete(row)
    session.commit()


@router.post("")
async def mcp_jsonrpc_endpoint(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not getattr(settings, "mcp_enabled", False):
        raise HTTPException(status_code=503, detail="MCP Server 未启用")

    auth_header = request.headers.get("authorization", "")
    raw_token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    try:
        token_row = authenticate_mcp_token(session, raw_token)
    except McpAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from None

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是合法 JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON-RPC 对象")

    client_ip = request.client.host if request.client else None
    try:
        return handle_mcp_jsonrpc(
            session,
            token=token_row,
            payload=payload,
            settings=settings,
            client_ip=client_ip,
        )
    except McpAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
