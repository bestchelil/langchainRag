"""RAG 问答编排服务：串联混合检索、澄清门控与真流式 LLM 生成（Phase 3）。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from backend.app.config import Settings, get_settings
from backend.app.core.ports import LLMProvider
from backend.app.services.qa import query_gate
from backend.app.services.retrieval import (
    EvidenceBundle,
    KnowledgeRetriever,
    RetrievalOptions,
    build_context_text,
)

logger = logging.getLogger(__name__)

RAG_SYSTEM_PROMPT = (
    "你是一名{assistant_role}。请**仅依据**下面提供的检索文档片段与知识图谱关联信息回答用户问题，"
    "不要编造片段或图谱中不存在的结论或参数。\n"
    "当提供【知识图谱关联信息】时，可结合跨段落的实体关系脉络进行推理整合，但核心事实仍以文档片段为准。\n"
    "回答时请在关键结论后标注来源，格式为【文件名 · 第M页】（若未标注页码则写【文件名】）。\n"
    "如果检索片段和图谱中均没有相关信息，请明确说明“未在已关联的知识库文档中找到相关依据”。"
)


def build_rag_messages(
    query: str,
    bundle: EvidenceBundle,
    *,
    history: Sequence[Mapping[str, str]] = (),
    assistant_role: str = "技术文档问答助手",
) -> list[dict[str, str]]:
    """基于 EvidenceBundle 与最近对话历史组装标准消息列表。"""
    context_text = build_context_text(bundle.context_blocks).strip()
    if not context_text:
        context_text = "（本次检索未命中相关文档片段）"

    sections = [
        RAG_SYSTEM_PROMPT.format(assistant_role=assistant_role),
        f"【检索到的文档片段】\n{context_text}",
    ]
    # Phase 4 GraphRAG 预留渲染位：有图谱关系摘要时自动并入双轨上下文
    if bundle.graph_summary.strip():
        sections.append(f"【知识图谱关联信息】\n{bundle.graph_summary.strip()}")

    messages: list[dict[str, str]] = [{"role": "system", "content": "\n\n".join(sections)}]
    for item in list(history)[-10:]:
        role = str(item.get("role", "")).strip()
        content = str(item.get("content", "")).strip()
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": query.strip()})
    return messages


class KnowledgeQAService:
    """负责检索证据获取、澄清门控判定与真流式 RAG 问答的统一服务。"""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        retriever: KnowledgeRetriever | None = None,
        fallback_retrieve: Callable[[str, Sequence[str]], EvidenceBundle] | None = None,
        settings: Settings | None = None,
        gate_llm: LLMProvider | None = None,
        clarify_llm: LLMProvider | None = None,
    ) -> None:
        self.llm = llm
        self.retriever = retriever
        self.fallback_retrieve = fallback_retrieve
        self.settings = settings or get_settings()
        self.gate_llm = gate_llm
        self.clarify_llm = clarify_llm

    def _retrieve_bundle(
        self,
        *,
        query: str,
        knowledge_base_ids: Sequence[str],
        options: RetrievalOptions | None,
    ) -> EvidenceBundle:
        if self.retriever is not None:
            return self.retriever.retrieve(
                query=query,
                knowledge_base_ids=knowledge_base_ids,
                options=options,
            )
        if self.fallback_retrieve is not None:
            return self.fallback_retrieve(query, knowledge_base_ids)
        return EvidenceBundle(
            query=query,
            knowledge_base_ids=list(knowledge_base_ids),
            budget_chars=int(getattr(self.settings, "retrieval_budget_chars", 4000)),
            retrieval_meta={"mode": "none", "warnings": ["检索服务未配置"]},
        )

    def stream_answer(
        self,
        *,
        query: str,
        knowledge_base_ids: Sequence[str],
        history: Sequence[Mapping[str, str]] = (),
        options: RetrievalOptions | None = None,
        gate_enabled: bool | None = None,
    ) -> Iterator[dict[str, Any]]:
        """执行检索 + 可选门控 + 真流式回答，产出标准化 SSE 事件字典流。"""
        clean_query = query.strip()
        try:
            bundle = self._retrieve_bundle(
                query=clean_query,
                knowledge_base_ids=knowledge_base_ids,
                options=options,
            )
        except Exception as exc:
            logger.warning("RAG 检索阶段失败: %s", type(exc).__name__)
            yield {
                "event": "error",
                "data": {"code": "RETRIEVAL_FAILED", "message": "知识库检索失败，请稍后重试"},
            }
            yield {
                "event": "done",
                "data": {
                    "answer": "知识库检索失败，请检查向量库或稍后重试。",
                    "status": "failed",
                    "error_code": "RETRIEVAL_FAILED",
                    "thinking_trace": "",
                    "tool_calls": [],
                    "citations": [],
                    "graph_triples": [],
                    "graph_summary": "",
                    "clarifications": [],
                    "retrieval_meta": {},
                },
            }
            return

        citations_payload = [c.to_dict() for c in bundle.citations]

        # 仅在命中证据且开启门控时执行 ask-or-answer 判定；零命中直接交给回答分支提示未找到
        effective_gate = (
            bool(gate_enabled)
            if gate_enabled is not None
            else bool(getattr(self.settings, "retrieval_gate_enabled", False))
        )
        if effective_gate and bundle.evidence_chunks:
            gate_sources = [ev.to_gate_dict() for ev in bundle.evidence_chunks]
            decision = query_gate.evaluate_gate(
                gate_sources,
                query_text=clean_query,
                settings=self.settings,
                llm_provider=self.gate_llm,
            )
            if decision.action == "clarify":
                clarifications = query_gate.generate_clarifications(
                    clean_query,
                    gate_sources,
                    settings=self.settings,
                    llm_provider=self.clarify_llm,
                )
                if clarifications:
                    for cit in citations_payload:
                        yield {"event": "citation", "data": cit}
                    yield {
                        "event": "clarification",
                        "data": {
                            "reason": decision.reason,
                            "source": decision.source,
                            "options": clarifications,
                        },
                    }
                    hint_answer = (
                        "这个问题在已检索文档中可能对应多个方向，请选择您想深入了解的一项：\n"
                        + "\n".join(f"{i}. {opt}" for i, opt in enumerate(clarifications, 1))
                    )
                    yield {
                        "event": "done",
                        "data": {
                            "answer": hint_answer,
                            "status": "clarification",
                            "gate_reason": decision.reason,
                            "thinking_trace": "",
                            "tool_calls": [],
                            "citations": citations_payload,
                            "graph_triples": bundle.graph_triples,
                            "graph_summary": bundle.graph_summary,
                            "clarifications": clarifications,
                            "retrieval_meta": bundle.retrieval_meta,
                        },
                    }
                    return

        for cit in citations_payload:
            yield {"event": "citation", "data": cit}

        messages = build_rag_messages(
            clean_query,
            bundle,
            history=history,
            assistant_role=getattr(self.settings, "qa_assistant_role", "技术文档问答助手"),
        )

        answer_parts: list[str] = []
        try:
            for delta in self.llm.stream(messages):
                if delta:
                    answer_parts.append(delta)
                    yield {"event": "token", "data": {"delta": delta}}
            full_answer = "".join(answer_parts)
            if not full_answer.strip():
                raise ValueError("empty model response")
        except Exception as exc:
            logger.warning("RAG 生成阶段失败: %s", type(exc).__name__)
            fallback_answer = (
                "回答生成暂不可用，以下仅为检索参考依据。\n"
                f"本次命中 {len(bundle.evidence_chunks)} 个证据子块、"
                f"展开 {len(bundle.context_blocks)} 段上下文"
                f"（{bundle.context_chars}/{bundle.budget_chars} 字符），请核对引用出处。"
            )
            yield {
                "event": "error",
                "data": {"code": "GENERATION_FAILED", "message": "模型生成失败，已退回仅检索模式"},
            }
            yield {
                "event": "done",
                "data": {
                    "answer": fallback_answer,
                    "status": "retrieval_only",
                    "error_code": "GENERATION_FAILED",
                    "thinking_trace": "",
                    "tool_calls": [],
                    "citations": citations_payload,
                    "graph_triples": bundle.graph_triples,
                    "graph_summary": bundle.graph_summary,
                    "clarifications": [],
                    "retrieval_meta": bundle.retrieval_meta,
                },
            }
            return

        yield {
            "event": "done",
            "data": {
                "answer": full_answer,
                "status": "generated",
                "thinking_trace": "",
                "tool_calls": [],
                "citations": citations_payload,
                "graph_triples": bundle.graph_triples,
                "graph_summary": bundle.graph_summary,
                "clarifications": [],
                "retrieval_meta": bundle.retrieval_meta,
            },
        }
