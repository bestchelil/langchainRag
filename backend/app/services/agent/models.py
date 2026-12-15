"""ReAct Agent 领域契约与跨工具证据去重累积器。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from backend.app.services.retrieval import CitationItem, build_graph_summary


@dataclass
class AgentToolResult:
    """单次工具调用的标准化双视图输出。

    - public_output: 推送给 SSE `tool_result` 及持久化到 `ChatMessage.tool_calls` 的精简结果；
    - llm_observation: 写入 `ToolMessage.content` 供模型下一步推理的结构化证据；
    - citations / graph_triples: 供 `EvidenceCollector` 去重累积并推送前端溯源。
    """

    public_output: dict[str, Any]
    llm_observation: dict[str, Any]
    citations: list[CitationItem] = field(default_factory=list)
    graph_triples: list[dict[str, Any]] = field(default_factory=list)


class EvidenceCollector:
    """维护单轮 ReAct 对话中跨工具调用累积的引用与图谱三元组。"""

    def __init__(self) -> None:
        self._citations_by_chunk: dict[str, CitationItem] = {}
        self._triples_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}

    def absorb(
        self,
        *,
        citations: Sequence[CitationItem] = (),
        graph_triples: Sequence[Mapping[str, Any]] = (),
    ) -> list[CitationItem]:
        """合并新增引用与图谱三元组，返回本次首次出现的新引用列表。"""
        newly_added: list[CitationItem] = []

        for cit in citations:
            cid = str(cit.chunk_id or "").strip()
            if not cid:
                continue
            existing = self._citations_by_chunk.get(cid)
            if existing is not None:
                merged_channels = list(existing.retrieval_channels)
                for ch in cit.retrieval_channels:
                    if ch and ch not in merged_channels:
                        merged_channels.append(ch)
                updated_parent = existing.parent_content or cit.parent_content
                self._citations_by_chunk[cid] = replace(
                    existing,
                    retrieval_channels=merged_channels,
                    parent_content=updated_parent,
                    score=max(float(existing.score), float(cit.score)),
                )
                continue

            next_index = len(self._citations_by_chunk) + 1
            indexed = replace(cit, index=next_index)
            self._citations_by_chunk[cid] = indexed
            newly_added.append(indexed)

        for triple in graph_triples:
            src = str(triple.get("source") or "").strip()
            rel = str(triple.get("relation") or "").strip()
            dst = str(triple.get("target") or "").strip()
            if not src or not rel or not dst:
                continue
            key = (src, rel, dst)
            existing_t = self._triples_by_key.get(key)
            if existing_t is None:
                self._triples_by_key[key] = dict(triple)
            else:
                new_weight = float(triple.get("weight") or 0.0)
                old_weight = float(existing_t.get("weight") or 0.0)
                if new_weight > old_weight:
                    existing_t["weight"] = new_weight
                old_cids = list(existing_t.get("source_chunk_ids") or [])
                for c in triple.get("source_chunk_ids") or []:
                    if c not in old_cids:
                        old_cids.append(c)
                if old_cids:
                    existing_t["source_chunk_ids"] = old_cids

        return newly_added

    def all_citations(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self._citations_by_chunk.values()]

    def all_triples(self) -> list[dict[str, Any]]:
        return list(self._triples_by_key.values())

    def graph_summary(self, *, max_chars: int = 1200) -> str:
        summary, _, _ = build_graph_summary(self.all_triples(), max_chars=max_chars)
        return summary

    def citation_count(self) -> int:
        return len(self._citations_by_chunk)
