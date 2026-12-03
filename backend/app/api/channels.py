"""Omnichannel IM bot webhook adapters (Feishu, WeCom, Slack)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.app.agent import run_react_agent
from backend.app.agent.tools import build_kb_tools
from backend.app.api.chat import get_agent_model_fn
from backend.app.config import Settings, get_settings
from backend.db.knowledge_models import KnowledgeBase
from backend.db.session import get_db

router = APIRouter(prefix="/channels", tags=["channels"])


class ChannelMessagePayload(BaseModel):
    knowledge_base_id: str | None = None
    challenge: str | None = None
    text: str = ""
    event: dict[str, Any] | None = None


def _reply_with_agent(
    *,
    session: Session,
    kb_id: str,
    question: str,
    settings: Settings,
    model_fn: Callable[[list[dict[str, str]]], str],
) -> dict[str, Any]:
    if session.get(KnowledgeBase, kb_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    tools = build_kb_tools(session, knowledge_base_ids=[kb_id], settings=settings)
    res = run_react_agent(
        question,
        tools=tools,
        model_fn=model_fn,
        max_steps=settings.agent_max_steps,
    )
    return {"answer": res.answer, "citations": res.citations}


@router.post("/feishu/webhook")
def feishu_webhook(
    payload: ChannelMessagePayload,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    model_fn: Callable[[list[dict[str, str]]], str] = Depends(get_agent_model_fn),
):
    if payload.challenge is not None:
        return {"challenge": payload.challenge}
    if not payload.knowledge_base_id or not payload.text.strip():
        raise HTTPException(status_code=422, detail="knowledge_base_id and text are required")
    return _reply_with_agent(
        session=session,
        kb_id=payload.knowledge_base_id,
        question=payload.text.strip(),
        settings=settings,
        model_fn=model_fn,
    )


@router.post("/wecom/webhook")
def wecom_webhook(
    payload: ChannelMessagePayload,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    model_fn: Callable[[list[dict[str, str]]], str] = Depends(get_agent_model_fn),
):
    if not payload.knowledge_base_id or not payload.text.strip():
        raise HTTPException(status_code=422, detail="knowledge_base_id and text are required")
    return _reply_with_agent(
        session=session,
        kb_id=payload.knowledge_base_id,
        question=payload.text.strip(),
        settings=settings,
        model_fn=model_fn,
    )


@router.post("/slack/events")
def slack_events(
    payload: ChannelMessagePayload,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    model_fn: Callable[[list[dict[str, str]]], str] = Depends(get_agent_model_fn),
):
    if payload.challenge is not None:
        return {"challenge": payload.challenge}
    text = payload.text.strip() or str((payload.event or {}).get("text", "")).strip()
    if not payload.knowledge_base_id or not text:
        raise HTTPException(status_code=422, detail="knowledge_base_id and text are required")
    return _reply_with_agent(
        session=session,
        kb_id=payload.knowledge_base_id,
        question=text,
        settings=settings,
        model_fn=model_fn,
    )
