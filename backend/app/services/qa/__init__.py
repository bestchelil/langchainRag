"""RAG 问答与澄清门控服务包（Phase 3）。"""

from backend.app.services.qa.llm_adapter import (
    CallableLLMProvider,
    CallableToolCallingLLMProvider,
    LangChainLLMProvider,
)
from backend.app.services.qa.qa_service import KnowledgeQAService, build_rag_messages
from backend.app.services.qa.query_gate import (
    GateDecision,
    evaluate_gate,
    generate_clarifications,
)

__all__ = [
    "CallableLLMProvider",
    "CallableToolCallingLLMProvider",
    "GateDecision",
    "KnowledgeQAService",
    "LangChainLLMProvider",
    "build_rag_messages",
    "evaluate_gate",
    "generate_clarifications",
]
