"""MCP Server 独立只读协议层：Token 哈希鉴权、JSON-RPC 2.0 工具分发与审计落库。"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services.graph_rag import get_graph_store
from backend.app.services.kb_pipeline import (
    _vector_configured,
    build_kb_embeddings,
    build_kb_vector_backend,
)
from backend.app.services.retrieval import (
    HybridGraphRetriever,
    KnowledgeRetriever,
    RetrievalOptions,
)
from backend.db.integration_models import McpApiToken
from backend.db.knowledge_models import KnowledgeBase
from backend.db.models import AuditLog


class McpAuthError(PermissionError):
    """MCP Token 无效、禁用或过期。"""


class McpAccessError(PermissionError):
    """请求访问未授权的知识库或越权操作。"""


def hash_mcp_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_mcp_token(
    session: Session,
    *,
    name: str,
    tenant_id: str | None,
    created_by: str,
    knowledge_base_ids: Sequence[str],
    expires_at: datetime | None = None,
) -> tuple[McpApiToken, str]:
    """签发独立只读 MCP Token，仅返回一次明文，库内只存 SHA-256 哈希。"""
    raw = f"mcp_{secrets.token_urlsafe(32)}"
    clean_kbs = list(
        dict.fromkeys(str(k).strip() for k in knowledge_base_ids if str(k or "").strip())
    )
    token_row = McpApiToken(
        name=name.strip(),
        token_prefix=raw[:14],
        token_hash=hash_mcp_token(raw),
        tenant_id=tenant_id,
        created_by=created_by,
        knowledge_base_ids=clean_kbs,
        enabled=True,
        expires_at=expires_at,
    )
    session.add(token_row)
    session.commit()
    session.refresh(token_row)
    return token_row, raw


def authenticate_mcp_token(session: Session, raw_token: str) -> McpApiToken:
    """校验 Bearer MCP Token 有效性及过期时间。"""
    cleaned = str(raw_token or "").strip()
    if not cleaned:
        raise McpAuthError("缺少 MCP Bearer Token")
    row = session.scalar(
        select(McpApiToken).where(McpApiToken.token_hash == hash_mcp_token(cleaned))
    )
    if row is None or not row.enabled:
        raise McpAuthError("MCP Token 无效或已被禁用")
    if row.expires_at is not None:
        exp = (
            row.expires_at.astimezone(UTC)
            if row.expires_at.tzinfo
            else row.expires_at.replace(tzinfo=UTC)
        )
        if exp <= datetime.now(UTC):
            raise McpAuthError("MCP Token 已过期")
    row.last_used_at = datetime.now(UTC)
    session.flush()
    return row


def _authorized_kb_ids(session: Session, token: McpApiToken) -> list[str]:
    bound = [str(x) for x in (token.knowledge_base_ids or []) if x]
    if not bound:
        return []
    stmt = select(KnowledgeBase.id).where(KnowledgeBase.id.in_(bound))
    if token.tenant_id is not None:
        stmt = stmt.where(KnowledgeBase.tenant_id == token.tenant_id)
    return list(session.scalars(stmt).all())


_MCP_TOOLS = [
    {
        "name": "search_knowledge",
        "description": "在已授权的知识库中执行混合检索（仅限只读 viewer 权限与 ready 文档）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索查询文本"},
                "knowledge_base_id": {
                    "type": "string",
                    "description": "可选：限定单个已授权知识库 ID",
                },
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "query_graph",
        "description": "在已授权且开启图谱的知识库中执行多跳知识图谱子图查询。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "实体或问题文本"},
                "knowledge_base_id": {"type": "string", "description": "目标知识库 ID"},
                "hops": {"type": "integer", "minimum": 1, "maximum": 3, "default": 2},
            },
            "required": ["query", "knowledge_base_id"],
        },
    },
]


def _default_retriever(session: Session, settings: Settings) -> KnowledgeRetriever:
    if not _vector_configured(settings):
        raise RuntimeError("向量检索服务未配置")
    return HybridGraphRetriever(
        session=session,
        embeddings=build_kb_embeddings(settings),
        vector_store=build_kb_vector_backend(settings),
        settings=settings,
    )


def handle_mcp_jsonrpc(
    session: Session,
    *,
    token: McpApiToken,
    payload: dict[str, Any],
    settings: Settings,
    retriever: KnowledgeRetriever | None = None,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """处理标准 JSON-RPC 2.0 MCP 请求（initialize / ping / tools/list / tools/call）。"""
    req_id = payload.get("id")
    method = str(payload.get("method") or "").strip()
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    def _ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return _ok(
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "langchainrag-mcp", "version": "1.0.0"},
            }
        )
    if method == "ping":
        return _ok({})
    if method == "tools/list":
        return _ok({"tools": _MCP_TOOLS})
    if method != "tools/call":
        return _err(-32601, f"Method not found: {method}")

    tool_name = str(params.get("name") or "").strip()
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    auth_kbs = _authorized_kb_ids(session, token)
    if not auth_kbs:
        raise McpAccessError("当前 MCP Token 未绑定任何有效知识库")

    if tool_name == "search_knowledge":
        query = str(args.get("query") or "").strip()
        if not query:
            return _err(-32602, "query 不能为空")
        target_kb = str(args.get("knowledge_base_id") or "").strip()
        if target_kb:
            if target_kb not in auth_kbs:
                raise McpAccessError("无权访问目标知识库")
            scope_kbs = [target_kb]
        else:
            scope_kbs = auth_kbs
        top_k = max(1, min(20, int(args.get("top_k") or 5)))
        active_retriever = retriever or _default_retriever(session, settings)
        bundle = active_retriever.retrieve(
            query=query,
            knowledge_base_ids=scope_kbs,
            options=RetrievalOptions(top_k=top_k),
        )
        session.add(
            AuditLog(
                user_id=token.created_by,
                username=f"mcp:{token.token_prefix}",
                action="mcp:search_knowledge",
                resource_type="knowledge_base",
                resource_id=scope_kbs[0],
                detail=f"query={query[:120]} hits={len(bundle.citations)}",
                ip=client_ip,
            )
        )
        session.commit()
        return _ok(
            {
                "content": [
                    {
                        "type": "text",
                        "text": "\n\n".join(
                            f"[{c.filename}] {c.content}" for c in bundle.context_blocks
                        )
                        or "未命中相关知识库片段",
                    }
                ],
                "structuredContent": {
                    "citations": [
                        {
                            "chunk_id": c.chunk_id,
                            "source_id": c.source_id,
                            "knowledge_base_id": c.knowledge_base_id,
                            "filename": c.filename,
                            "score": c.score,
                        }
                        for c in bundle.citations
                    ],
                    "graph_summary": bundle.graph_summary,
                },
            }
        )

    if tool_name == "query_graph":
        query = str(args.get("query") or "").strip()
        target_kb = str(args.get("knowledge_base_id") or "").strip()
        if not query or not target_kb:
            return _err(-32602, "query 与 knowledge_base_id 不能为空")
        if target_kb not in auth_kbs:
            raise McpAccessError("无权访问目标知识库")
        hops = max(1, min(3, int(args.get("hops") or 2)))
        store = get_graph_store(session, settings)
        sub = store.search_subgraph(
            knowledge_base_id=target_kb,
            query_terms=[query],
            hops=hops,
        )
        entities = list(sub.get("entities") or [])
        relations = list(sub.get("relations") or [])
        session.add(
            AuditLog(
                user_id=token.created_by,
                username=f"mcp:{token.token_prefix}",
                action="mcp:query_graph",
                resource_type="knowledge_base",
                resource_id=target_kb,
                detail=f"query={query[:120]} entities={len(entities)}",
                ip=client_ip,
            )
        )
        session.commit()
        return _ok(
            {
                "content": [
                    {
                        "type": "text",
                        "text": f"命中实体 {len(entities)} 个、关系 {len(relations)} 条",
                    }
                ],
                "structuredContent": {
                    "entities": entities,
                    "relations": relations,
                },
            }
        )

    return _err(-32602, f"未知 MCP 工具: {tool_name}")
