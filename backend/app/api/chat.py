"""Multi-turn KB RAG Chat API with SSE streaming (Phase 0 minimal RAG adapter)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import get_current_user
from backend.app.services.model_factory import create_model
from backend.db.chat_models import ChatMessage, ChatSession
from backend.db.knowledge_models import (
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db

router = APIRouter(prefix="/chat", tags=["chat"])


class CreateSessionRequest(BaseModel):
    title: str = Field(default="新对话", min_length=1, max_length=200)
    knowledge_base_ids: list[str] = Field(default_factory=list)
    agent_mode: str = Field(default="rag", pattern="^(rag|react)$")


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


class UpdateSessionRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    knowledge_base_ids: list[str] | None = None
    agent_mode: str | None = Field(default=None, pattern="^(rag|react)$")


def _authorize_kbs(session: Session, user: User, kb_ids: list[str]) -> list[str]:
    unique_ids = list(dict.fromkeys(kb_ids))
    for kb_id in unique_ids:
        kb = session.get(KnowledgeBase, kb_id)
        if kb is None:
            raise HTTPException(status_code=404, detail=f"知识库不存在: {kb_id}")
        if kb.tenant_id and user.tenant_id and kb.tenant_id != user.tenant_id:
            raise HTTPException(status_code=403, detail="跨租户访问被拒绝")
        if user.role != Role.admin:
            member = session.scalar(
                select(KnowledgeBaseMember).where(
                    KnowledgeBaseMember.knowledge_base_id == kb_id,
                    KnowledgeBaseMember.user_id == user.id,
                )
            )
            if member is None:
                raise HTTPException(status_code=403, detail=f"无知识库访问权限: {kb_id}")
    return unique_ids


def get_chat_model_fn(
    settings: Settings = Depends(get_settings),
) -> Callable[[list[dict[str, str]]], str]:
    """Build default LangChain model invocation callable; overridable in tests."""
    model = create_model(settings=settings)

    def _invoke(messages: list[dict[str, str]]) -> str:
        lc_msgs: list[BaseMessage] = []
        for m in messages:
            role = m["role"]
            if role == "system":
                lc_msgs.append(SystemMessage(content=m["content"]))
            elif role == "assistant":
                lc_msgs.append(AIMessage(content=m["content"]))
            else:
                lc_msgs.append(HumanMessage(content=m["content"]))
        resp = model.invoke(lc_msgs)
        return str(resp.content)

    return _invoke


def _retrieve_baseline_context(
    session: Session,
    *,
    knowledge_base_ids: list[str],
    query: str,
    limit: int = 5,
) -> tuple[str, list[dict[str, Any]]]:
    """Minimal scoped chunk lookup for Phase 0; replaced by HybridGraphRetriever in Phase 3-4."""
    term = query.strip()
    if not term or not knowledge_base_ids:
        return "", []
    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource)
        .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.knowledge_base_id.in_(knowledge_base_ids),
            KnowledgeSource.status == "ready",
            or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            KnowledgeChunk.content.contains(term, autoescape=True),
        )
        .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        .limit(limit)
    ).all()
    parts: list[str] = []
    citations: list[dict[str, Any]] = []
    for chunk, source in rows:
        parts.append(f"[{source.filename} · #{chunk.sequence}]\n{chunk.content}")
        citations.append(
            {
                "chunk_id": chunk.id,
                "source_id": source.id,
                "filename": source.filename,
                "page": chunk.page,
            }
        )
    return "\n\n".join(parts), citations


@router.post("/sessions", status_code=201)
def create_session(
    payload: CreateSessionRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    kb_ids = _authorize_kbs(session, current_user, payload.knowledge_base_ids)
    chat_sess = ChatSession(
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        title=payload.title.strip(),
        knowledge_base_ids=kb_ids,
        agent_mode=payload.agent_mode,
    )
    session.add(chat_sess)
    session.commit()
    session.refresh(chat_sess)
    return {
        "id": chat_sess.id,
        "title": chat_sess.title,
        "knowledge_base_ids": chat_sess.knowledge_base_ids,
        "agent_mode": chat_sess.agent_mode,
        "created_at": chat_sess.created_at.isoformat() if chat_sess.created_at else None,
        "updated_at": chat_sess.updated_at.isoformat() if chat_sess.updated_at else None,
    }


@router.get("/sessions")
def list_sessions(
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = session.scalars(
        select(ChatSession)
        .where(ChatSession.user_id == current_user.id)
        .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
    ).all()
    return [
        {
            "id": r.id,
            "title": r.title,
            "knowledge_base_ids": r.knowledge_base_ids,
            "agent_mode": r.agent_mode,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in rows
    ]


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: str,
    payload: UpdateSessionRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    chat_sess = session.get(ChatSession, session_id)
    if chat_sess is None or chat_sess.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="会话标题不能为空")
        chat_sess.title = title
    if payload.knowledge_base_ids is not None:
        chat_sess.knowledge_base_ids = _authorize_kbs(
            session, current_user, payload.knowledge_base_ids
        )
    if payload.agent_mode is not None:
        chat_sess.agent_mode = payload.agent_mode
    session.commit()
    session.refresh(chat_sess)
    return {
        "id": chat_sess.id,
        "title": chat_sess.title,
        "knowledge_base_ids": chat_sess.knowledge_base_ids,
        "agent_mode": chat_sess.agent_mode,
        "created_at": chat_sess.created_at.isoformat() if chat_sess.created_at else None,
        "updated_at": chat_sess.updated_at.isoformat() if chat_sess.updated_at else None,
    }


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: str,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    chat_sess = session.get(ChatSession, session_id)
    if chat_sess is None or chat_sess.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    session.delete(chat_sess)
    session.commit()


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: str,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    chat_sess = session.get(ChatSession, session_id)
    if chat_sess is None or chat_sess.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    rows = session.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.asc())
    ).all()
    return [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "thinking_trace": m.thinking_trace,
            "tool_calls": m.tool_calls,
            "citations": m.citations,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in rows
    ]


@router.post("/sessions/{session_id}/messages")
def send_message_sse(
    session_id: str,
    payload: SendMessageRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    model_fn: Callable[[list[dict[str, str]]], str] = Depends(get_chat_model_fn),
):
    chat_sess = session.get(ChatSession, session_id)
    if chat_sess is None or chat_sess.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="会话不存在")

    history_rows = session.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.asc())
    ).all()
    history = [{"role": r.role, "content": r.content} for r in history_rows[-10:]]

    user_msg = ChatMessage(
        session_id=session_id,
        role="user",
        content=payload.content.strip(),
        tool_calls=[],
        citations=[],
    )
    session.add(user_msg)
    session.commit()

    context_text, citations = _retrieve_baseline_context(
        session,
        knowledge_base_ids=list(chat_sess.knowledge_base_ids or []),
        query=user_msg.content,
    )

    system_prompt = (
        "你是一个技术文档知识库问答助手。请仅依据提供的文档片段回答用户问题，"
        "若片段中未找到答案请如实说明。\n\n"
        f"【检索片段】\n{context_text or '（未命中相关片段）'}"
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        *history,
        {"role": "user", "content": user_msg.content},
    ]

    def event_stream() -> Iterator[str]:
        for cit in citations:
            yield f"event: citation\ndata: {json.dumps(cit, ensure_ascii=False)}\n\n"

        answer = model_fn(messages)
        for idx in range(0, len(answer), 32):
            chunk = answer[idx : idx + 32]
            yield f"event: token\ndata: {json.dumps({'delta': chunk}, ensure_ascii=False)}\n\n"

        assistant_msg = ChatMessage(
            session_id=session_id,
            role="assistant",
            content=answer,
            thinking_trace=None,
            tool_calls=[],
            citations=citations,
        )
        session.add(assistant_msg)
        session.commit()

        done_payload = {
            "answer": answer,
            "thinking_trace": "",
            "tool_calls": [],
            "citations": citations,
        }
        yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
