"""多轮知识库 RAG / ReAct Agent SSE 对话接口。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.core.ports import LLMProvider, ToolCallingLLMProvider
from backend.app.security import get_current_user
from backend.app.services.agent import ReActAgentRunner, build_agent_tools
from backend.app.services.graph_rag import (
    extract_query_entities,
    get_graph_store,
)
from backend.app.services.isolated_milvus import IsolatedMilvusBackend
from backend.app.services.knowledge_embedding import OpenAICompatibleEmbeddings
from backend.app.services.model_factory import create_model
from backend.app.services.qa import (
    CallableLLMProvider,
    KnowledgeQAService,
    LangChainLLMProvider,
)
from backend.app.services.retrieval import (
    CitationItem,
    EvidenceBundle,
    EvidenceChunk,
    HybridGraphRetriever,
    KnowledgeRetriever,
    allocate_dual_track_budget,
    build_graph_summary,
    expand_parents,
    merge_with_budget,
)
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
    """保留兼容依赖入口，供单测通过 dependency_overrides 注入同步问答替身。"""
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


def _vector_search_configured(settings: Settings) -> bool:
    return bool(
        str(getattr(settings, "embedding_base_url", "") or "").strip()
        and str(getattr(settings, "embedding_api_key", "") or "").strip()
        and str(getattr(settings, "isolated_milvus_uri", "") or "").strip()
        and str(getattr(settings, "isolated_milvus_collection", "") or "").strip()
    )


def _fallback_literal_bundle(
    session: Session,
    *,
    query: str,
    knowledge_base_ids: Sequence[str],
    budget_chars: int = 4000,
    settings: Settings | None = None,
) -> EvidenceBundle:
    """当环境未配置向量库/Embedding 时，提供带父块展开与可选 Graph 协同的 SQL 检索兜底。"""
    term = query.strip()
    kb_ids = [kid for kid in knowledge_base_ids if kid and kid.strip()]
    if not term or not kb_ids:
        return EvidenceBundle(
            query=term,
            knowledge_base_ids=kb_ids,
            budget_chars=budget_chars,
            retrieval_meta={"mode": "literal_fallback", "warnings": ["未关联知识库或查询为空"]},
        )

    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource)
        .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.knowledge_base_id.in_(kb_ids),
            KnowledgeSource.status == "ready",
            or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
            KnowledgeChunk.content.contains(term, autoescape=True),
        )
        .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        .limit(5)
    ).all()

    seen_cids = {c.id for c, _ in rows}
    evidence_chunks = [
        EvidenceChunk(
            chunk_id=chunk.id,
            source_id=source.id,
            knowledge_base_id=source.knowledge_base_id,
            filename=source.filename,
            sequence=chunk.sequence,
            parent_id=chunk.parent_id,
            parent_sequence=None,
            content=chunk.content,
            page=chunk.page,
            block_type=chunk.block_type,
            locators=list(chunk.locators) if isinstance(chunk.locators, list) else [],
            score=1.0,
            rank=idx,
            retrieval_channels=["literal"],
        )
        for idx, (chunk, source) in enumerate(rows, start=1)
    ]

    # 若 KB 开启图谱，即使未配向量库也可附带 Graph k-hop 三元组与证据切片
    all_triples: list[dict[str, Any]] = []
    default_g = bool(getattr(settings, "kb_default_graph_enabled", False)) if settings else False
    kbs = list(session.scalars(select(KnowledgeBase).where(KnowledgeBase.id.in_(kb_ids))).all())
    graph_kbs = [
        kb
        for kb in kbs
        if bool((kb.retrieval_config or {}).get("graph_enabled", default_g))
    ]
    if graph_kbs:
        gstore = get_graph_store(session, settings)
        terms = extract_query_entities(term)
        extra_cids: list[str] = []
        for kb in graph_kbs:
            hops = int((kb.retrieval_config or {}).get("graph_hops", 2) or 2)
            sub = gstore.search_subgraph(
                knowledge_base_id=kb.id,
                query_terms=terms,
                hops=max(1, min(3, hops)),
                limit=20,
                max_relations=50,
                max_source_chunks=10,
            )
            all_triples.extend(list(sub.get("triples") or []))
            for cid in sub.get("chunk_ids") or []:
                if cid not in seen_cids:
                    seen_cids.add(cid)
                    extra_cids.append(cid)
        if extra_cids:
            extra_rows = session.execute(
                select(KnowledgeChunk, KnowledgeSource)
                .join(KnowledgeSource, KnowledgeChunk.source_id == KnowledgeSource.id)
                .where(
                    KnowledgeChunk.id.in_(extra_cids),
                    KnowledgeSource.knowledge_base_id.in_(kb_ids),
                    KnowledgeSource.status == "ready",
                    or_(KnowledgeChunk.chunk_role.is_(None), KnowledgeChunk.chunk_role != "parent"),
                )
            ).all()
            for chunk, source in extra_rows:
                evidence_chunks.append(
                    EvidenceChunk(
                        chunk_id=chunk.id,
                        source_id=source.id,
                        knowledge_base_id=source.knowledge_base_id,
                        filename=source.filename,
                        sequence=chunk.sequence,
                        parent_id=chunk.parent_id,
                        parent_sequence=None,
                        content=chunk.content,
                        page=chunk.page,
                        block_type=chunk.block_type,
                        locators=list(chunk.locators) if isinstance(chunk.locators, list) else [],
                        score=0.5,
                        rank=len(evidence_chunks) + 1,
                        retrieval_channels=["graph"],
                        graph_score=0.5,
                    )
                )

    _, graph_quota = allocate_dual_track_budget(
        total_budget_chars=budget_chars,
        has_graph=bool(all_triples),
    )
    graph_summary, selected_triples, graph_used_chars = build_graph_summary(
        all_triples, max_chars=graph_quota
    )
    effective_text_budget = max(0, budget_chars - graph_used_chars)

    parent_groups = expand_parents(session, evidence_chunks)
    context_blocks, context_chars = merge_with_budget(
        parent_groups, budget_chars=effective_text_budget
    )
    parent_by_id = {g.block.parent_id: g.block.content for g in parent_groups if g.block.parent_id}
    citations = [
        CitationItem(
            index=idx,
            chunk_id=ev.chunk_id,
            source_id=ev.source_id,
            knowledge_base_id=ev.knowledge_base_id,
            filename=ev.filename,
            page=ev.page,
            sequence=ev.sequence,
            content=ev.content,
            parent_content=parent_by_id.get(ev.parent_id) if ev.parent_id else None,
            score=ev.score,
            locators=ev.locators,
            retrieval_channels=ev.retrieval_channels,
            graph_score=ev.graph_score,
        )
        for idx, ev in enumerate(evidence_chunks, start=1)
    ]
    return EvidenceBundle(
        query=term,
        knowledge_base_ids=kb_ids,
        evidence_chunks=evidence_chunks,
        context_blocks=context_blocks,
        citations=citations,
        context_chars=context_chars,
        budget_chars=budget_chars,
        graph_triples=selected_triples,
        graph_summary=graph_summary,
        retrieval_meta={
            "mode": "literal_fallback",
            "hit_count": len(evidence_chunks),
            "graph_triple_count": len(selected_triples),
        },
    )


def _build_entity_llm(settings: Settings) -> LLMProvider | None:
    if not bool(getattr(settings, "graph_query_entity_llm_enabled", True)):
        return None
    if not str(getattr(settings, "deepseek_api_key", "") or "").strip():
        return None
    return LangChainLLMProvider(
        create_model(temperature=0.1, max_tokens=1024, settings=settings)
    )


def _build_chat_retriever(
    session: Session,
    settings: Settings,
) -> KnowledgeRetriever | None:
    if not _vector_search_configured(settings):
        return None
    embeddings = OpenAICompatibleEmbeddings(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
    )
    backend = IsolatedMilvusBackend(
        uri=settings.isolated_milvus_uri,
        collection_name=settings.isolated_milvus_collection,
        dimension=settings.embedding_dim,
    )
    return HybridGraphRetriever(
        session=session,
        embeddings=embeddings,
        vector_store=backend,
        graph_store=get_graph_store(session, settings),
        settings=settings,
        entity_llm=_build_entity_llm(settings),
    )


def get_tool_calling_llm(
    settings: Settings = Depends(get_settings),
) -> ToolCallingLLMProvider:
    """构造支持原生 Tool Calling 的默认大模型适配器，供依赖覆写替换。"""
    return LangChainLLMProvider(create_model(settings=settings))


def get_agent_runner_factory(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Callable[[Sequence[str]], ReActAgentRunner]:
    """按请求已鉴权的 KB 列表按需构建绑定限权工具的 ReActAgentRunner。"""

    def _build(authorized_kb_ids: Sequence[str]) -> ReActAgentRunner:
        override_llm = request.app.dependency_overrides.get(get_tool_calling_llm)
        llm: ToolCallingLLMProvider = (
            override_llm()
            if override_llm is not None
            else get_tool_calling_llm(settings=settings)
        )
        retriever = _build_chat_retriever(session, settings)
        graph_store = get_graph_store(session, settings)
        tools = build_agent_tools(
            session=session,
            authorized_kb_ids=authorized_kb_ids,
            settings=settings,
            retriever=retriever,
            graph_store=graph_store,
            fallback_retrieve=lambda q, kb_ids: _fallback_literal_bundle(
                session,
                query=q,
                knowledge_base_ids=kb_ids,
                budget_chars=int(getattr(settings, "retrieval_budget_chars", 4000)),
                settings=settings,
            ),
        )
        return ReActAgentRunner(
            llm=llm,
            tools=tools,
            authorized_kb_ids=authorized_kb_ids,
            settings=settings,
        )

    return _build


def get_qa_service(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> KnowledgeQAService:
    """装配 Phase 4 HybridGraphRetriever 与 KnowledgeQAService，并兼容测试覆盖。"""
    override_fn = request.app.dependency_overrides.get(get_chat_model_fn)
    llm: LLMProvider
    if override_fn is not None:
        llm = CallableLLMProvider(override_fn())
    else:
        llm = LangChainLLMProvider(create_model(settings=settings))

    retriever = _build_chat_retriever(session, settings)

    return KnowledgeQAService(
        llm=llm,
        retriever=retriever,
        fallback_retrieve=lambda q, kb_ids: _fallback_literal_bundle(
            session,
            query=q,
            knowledge_base_ids=kb_ids,
            budget_chars=int(getattr(settings, "retrieval_budget_chars", 4000)),
            settings=settings,
        ),
        settings=settings,
    )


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
            "graph_triples": list(m.graph_triples or []),
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in rows
    ]


def _resolve_gate_override(session: Session, kb_ids: list[str]) -> bool | None:
    if len(kb_ids) != 1:
        return None
    kb = session.get(KnowledgeBase, kb_ids[0])
    if kb is not None and isinstance(kb.retrieval_config, dict):
        gate_val = kb.retrieval_config.get("gate_enabled")
        if isinstance(gate_val, bool):
            return gate_val
    return None


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/sessions/{session_id}/messages")
def send_message_sse(
    session_id: str,
    payload: SendMessageRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    qa_service: KnowledgeQAService = Depends(get_qa_service),
    agent_runner_factory: Callable[[Sequence[str]], ReActAgentRunner] = Depends(
        get_agent_runner_factory
    ),
):
    chat_sess = session.get(ChatSession, session_id)
    if chat_sess is None or chat_sess.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="会话不存在")

    # 发消息前再次校验证书与成员权限，防止创建会话后成员被移除导致越权。
    kb_ids = _authorize_kbs(session, current_user, list(chat_sess.knowledge_base_ids or []))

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

    agent_mode = chat_sess.agent_mode or "rag"
    gate_override = _resolve_gate_override(session, kb_ids)

    def event_stream() -> Iterator[str]:
        if agent_mode == "react":
            runner = agent_runner_factory(kb_ids)
            event_iter = runner.stream_answer(
                query=user_msg.content,
                history=history,
            )
        else:
            event_iter = qa_service.stream_answer(
                query=user_msg.content,
                knowledge_base_ids=kb_ids,
                history=history,
                gate_enabled=gate_override,
            )

        final_done: dict[str, Any] | None = None
        for ev in event_iter:
            ev_name = str(ev["event"])
            ev_data = dict(ev["data"])
            if ev_name == "done":
                final_done = ev_data
            yield _format_sse(ev_name, ev_data)

        if final_done is not None:
            assistant_msg = ChatMessage(
                session_id=session_id,
                role="assistant",
                content=str(final_done.get("answer", "")),
                thinking_trace=final_done.get("thinking_trace") or None,
                tool_calls=list(final_done.get("tool_calls") or []),
                citations=list(final_done.get("citations") or []),
                graph_triples=list(final_done.get("graph_triples") or []),
            )
            session.add(assistant_msg)
            session.commit()

    return StreamingResponse(event_stream(), media_type="text/event-stream")
