"""混合检索与父块上下文组装包（Phase 3）。"""

from backend.app.services.retrieval.budget import (
    ParentGroup,
    build_context_text,
    expand_parents,
    format_context_header,
    merge_with_budget,
)
from backend.app.services.retrieval.models import (
    CitationItem,
    ContextBlock,
    EvidenceBundle,
    EvidenceChunk,
    RetrievalMode,
    RetrievalOptions,
)
from backend.app.services.retrieval.retriever import KnowledgeRetriever

__all__ = [
    "CitationItem",
    "ContextBlock",
    "EvidenceBundle",
    "EvidenceChunk",
    "KnowledgeRetriever",
    "ParentGroup",
    "RetrievalMode",
    "RetrievalOptions",
    "build_context_text",
    "expand_parents",
    "format_context_header",
    "merge_with_budget",
]
