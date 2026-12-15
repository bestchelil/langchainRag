"""混合检索与父块上下文组装包（Phase 3）。"""

from backend.app.services.retrieval.budget import (
    ParentGroup,
    allocate_dual_track_budget,
    build_context_text,
    build_graph_summary,
    expand_parents,
    format_context_header,
    merge_with_budget,
)
from backend.app.services.retrieval.graph_retriever import HybridGraphRetriever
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
    "HybridGraphRetriever",
    "KnowledgeRetriever",
    "ParentGroup",
    "RetrievalMode",
    "RetrievalOptions",
    "allocate_dual_track_budget",
    "build_context_text",
    "build_graph_summary",
    "expand_parents",
    "format_context_header",
    "merge_with_budget",
]
