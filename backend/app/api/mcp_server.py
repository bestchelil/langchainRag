"""MCP (Model Context Protocol) JSON-RPC 2.0 server endpoint for external AI clients."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.security import get_current_user
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage

router = APIRouter(prefix="/mcp", tags=["mcp"])


class McpRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: str | int | None = None
    method: str
    params: dict[str, Any] = {}


_TOOLS_CATALOG = [
    {
        "name": "search_knowledge_base",
        "description": "Search chunks within an authorized knowledge base.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "knowledge_base_id": {"type": "string"},
                "query": {"type": "string"},
                "top_k": {"type": "integer", "default": 5},
            },
            "required": ["knowledge_base_id", "query"],
        },
    },
    {
        "name": "query_wiki",
        "description": "Fetch a wiki page by slug within an authorized knowledge base.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "knowledge_base_id": {"type": "string"},
                "slug": {"type": "string"},
            },
            "required": ["knowledge_base_id", "slug"],
        },
    },
]


def _check_kb_access(session: Session, user: User, kb_id: str) -> None:
    kb = session.get(KnowledgeBase, kb_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if kb.tenant_id and user.tenant_id and kb.tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="跨租户访问被拒绝")
    if user.role == Role.admin:
        return
    member = session.scalar(
        select(KnowledgeBaseMember).where(
            KnowledgeBaseMember.knowledge_base_id == kb_id,
            KnowledgeBaseMember.user_id == user.id,
        )
    )
    if member is None:
        raise HTTPException(status_code=403, detail="无该知识库访问权限")


@router.post("")
def mcp_dispatch(
    req: McpRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if req.method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "langchainrag-weknora-mcp", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        }

    if req.method == "tools/list":
        return {"jsonrpc": "2.0", "id": req.id, "result": {"tools": _TOOLS_CATALOG}}

    if req.method == "tools/call":
        name = str(req.params.get("name", ""))
        args = req.params.get("arguments") or {}
        kb_id = str(args.get("knowledge_base_id", "")).strip()
        if not kb_id:
            raise HTTPException(status_code=422, detail="knowledge_base_id is required")
        _check_kb_access(session, current_user, kb_id)

        if name == "search_knowledge_base":
            query = str(args.get("query", "")).strip()
            top_k = min(max(int(args.get("top_k", 5)), 1), 20)
            rows = session.execute(
                select(KnowledgeChunk, KnowledgeSource.filename)
                .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
                .where(
                    KnowledgeSource.knowledge_base_id == kb_id,
                    KnowledgeChunk.content.contains(query, autoescape=True),
                )
                .limit(top_k)
            ).all()
            payload = [
                {"chunk_id": c.id, "filename": fn, "content": c.content} for c, fn in rows
            ]
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {"content": [{"type": "text", "text": str(payload)}], "items": payload},
            }

        if name == "query_wiki":
            slug = str(args.get("slug", "")).strip()
            page = session.scalar(
                select(WikiPage).where(
                    WikiPage.knowledge_base_id == kb_id,
                    WikiPage.slug == slug,
                )
            )
            if page is None:
                raise HTTPException(status_code=404, detail="Wiki 页面不存在")
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "content": [{"type": "text", "text": page.content}],
                    "title": page.title,
                    "version": page.version,
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req.id,
            "error": {"code": -32601, "message": f"Unknown tool: {name}"},
        }

    return {
        "jsonrpc": "2.0",
        "id": req.id,
        "error": {"code": -32601, "message": f"Method not found: {req.method}"},
    }
