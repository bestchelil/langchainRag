"""IM Channels Webhook 分发器：映射受控 RAG 会话、调用问答并记录审计日志。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services.channels.verifier import (
    RedisReplayProtector,
    ReplayProtector,
    get_replay_protector,
    verify_channel_signature,
)
from backend.app.services.connectors.crypto import decrypt_secrets
from backend.app.services.kb_pipeline import (
    _vector_configured,
    build_kb_embeddings,
    build_kb_vector_backend,
)
from backend.app.services.model_factory import create_model
from backend.app.services.qa import KnowledgeQAService, LangChainLLMProvider
from backend.app.services.retrieval import HybridGraphRetriever, RetrievalOptions
from backend.db.chat_models import ChatMessage, ChatSession
from backend.db.integration_models import ImChannel, ImChannelSessionMap
from backend.db.knowledge_models import KnowledgeBase
from backend.db.models import AuditLog


class ChannelPayloadError(ValueError):
    """Webhook 请求体解析失败或缺少必要文本内容。"""


def _extract_event_fields(platform: str, body: dict[str, Any]) -> tuple[str, str]:
    plat = platform.strip().lower()
    if plat == "feishu":
        event = body.get("event") if isinstance(body.get("event"), dict) else body
        msg = event.get("message") if isinstance(event.get("message"), dict) else {}
        chat_id = str(msg.get("chat_id") or event.get("chat_id") or "default").strip()
        raw_content = msg.get("content") or event.get("text") or ""
        text = str(raw_content)
        if isinstance(raw_content, str) and raw_content.strip().startswith("{"):
            try:
                parsed = json.loads(raw_content)
                text = str(parsed.get("text") or "")
            except json.JSONDecodeError:
                pass
        return chat_id, text.strip()

    if plat == "dingtalk":
        chat_id = str(body.get("conversationId") or body.get("senderStaffId") or "default").strip()
        text_obj = body.get("text") if isinstance(body.get("text"), dict) else {}
        text = str(text_obj.get("content") or body.get("content") or "").strip()
        return chat_id, text

    if plat == "wecom":
        chat_id = str(body.get("chat_id") or body.get("FromUserName") or "default").strip()
        text = str(body.get("content") or body.get("Content") or "").strip()
        return chat_id, text

    return "default", ""


def _build_default_qa_service(session: Session, settings: Settings) -> KnowledgeQAService:
    if not str(getattr(settings, "deepseek_api_key", "") or "").strip():
        raise RuntimeError("问答大模型未配置")
    model = create_model(temperature=0.2, max_tokens=1500, settings=settings)
    llm = LangChainLLMProvider(model)
    retriever = (
        HybridGraphRetriever(
            session=session,
            embeddings=build_kb_embeddings(settings),
            vector_store=build_kb_vector_backend(settings),
            settings=settings,
        )
        if _vector_configured(settings)
        else None
    )
    return KnowledgeQAService(llm=llm, retriever=retriever, settings=settings)


def handle_channel_webhook(
    session: Session,
    *,
    channel: ImChannel,
    headers: Mapping[str, str],
    raw_body: bytes,
    settings: Settings,
    qa_service: KnowledgeQAService | None = None,
    client_ip: str | None = None,
    now_ts: float | None = None,
    replay_protector: ReplayProtector | RedisReplayProtector | None = None,
) -> dict[str, Any]:
    """校验平台签名并执行受控 RAG 问答回复。"""
    secrets = decrypt_secrets(channel.secrets_encrypted, settings=settings)
    active_protector = replay_protector or get_replay_protector(settings)
    verify_channel_signature(
        platform=channel.platform,
        channel_id=channel.id,
        headers=headers,
        raw_body=raw_body,
        secrets=secrets,
        window_sec=int(getattr(settings, "channel_replay_window_sec", 300)),
        now_ts=now_ts,
        replay_protector=active_protector,
    )

    try:
        body = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise ChannelPayloadError("Webhook 请求体必须是合法 JSON") from exc
    if not isinstance(body, dict):
        raise ChannelPayloadError("Webhook 请求体必须是 JSON 对象")

    if channel.platform == "feishu" and body.get("type") == "url_verification":
        return {"challenge": str(body.get("challenge") or "")}

    external_chat_id, question = _extract_event_fields(channel.platform, body)
    if not question:
        raise ChannelPayloadError("未提取到有效文本问题")

    kb = session.get(KnowledgeBase, channel.knowledge_base_id)
    if kb is None:
        raise ChannelPayloadError("关联知识库不存在")

    mapping = session.scalar(
        select(ImChannelSessionMap).where(
            ImChannelSessionMap.channel_id == channel.id,
            ImChannelSessionMap.external_chat_id == external_chat_id,
        )
    )
    chat_session: ChatSession | None = (
        session.get(ChatSession, mapping.chat_session_id) if mapping is not None else None
    )
    if chat_session is None:
        chat_session = ChatSession(
            user_id=kb.created_by,
            tenant_id=kb.tenant_id,
            title=f"{channel.platform}:{external_chat_id[:40]}",
            knowledge_base_ids=[channel.knowledge_base_id],
            agent_mode="rag",  # 强制锁定 rag 模式
        )
        session.add(chat_session)
        session.flush()
        if mapping is None:
            session.add(
                ImChannelSessionMap(
                    channel_id=channel.id,
                    external_chat_id=external_chat_id,
                    chat_session_id=chat_session.id,
                )
            )
        else:
            mapping.chat_session_id = chat_session.id

    svc = qa_service or _build_default_qa_service(session, settings)
    done_data: dict[str, Any] = {}
    token_parts: list[str] = []
    for ev in svc.stream_answer(
        query=question,
        knowledge_base_ids=[channel.knowledge_base_id],
        options=RetrievalOptions(top_k=5),
        gate_enabled=False,
    ):
        ev_name = ev.get("event")
        ev_data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if ev_name == "token":
            token_parts.append(str(ev_data.get("delta") or ""))
        elif ev_name == "done":
            done_data = ev_data

    answer_text = str(done_data.get("answer") or "".join(token_parts)).strip()
    citations = list(done_data.get("citations") or [])

    session.add(
        ChatMessage(
            session_id=chat_session.id,
            role="user",
            content=question,
        )
    )
    session.add(
        ChatMessage(
            session_id=chat_session.id,
            role="assistant",
            content=answer_text,
            citations=citations,
        )
    )
    channel.last_event_at = datetime.now(UTC)
    session.add(
        AuditLog(
            user_id=kb.created_by,
            username=f"channel:{channel.platform}",
            action=f"channel:{channel.platform}:ask",
            resource_type="im_channel",
            resource_id=channel.id,
            detail=f"chat={external_chat_id} q={question[:120]}",
            ip=client_ip,
        )
    )
    session.commit()
    return {
        "reply": answer_text,
        "session_id": chat_session.id,
        "citations": citations,
    }
