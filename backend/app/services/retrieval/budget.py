"""父块去重展开与字符预算贪心合并（吸收自旧 retrieval_service 经验证策略）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.retrieval.models import ContextBlock, EvidenceChunk
from backend.db.knowledge_models import KnowledgeChunk


@dataclass
class ParentGroup:
    """一个候选父块及其名下按排名聚拢的命中子块列表。"""

    block: ContextBlock
    matching_children: list[EvidenceChunk]


def format_context_header(filename: str, sequence: int, page: int | None) -> str:
    """构造带来源文件、序号与页码的标准上下文标题行。"""
    name = filename.strip() or "未知文档"
    page_part = f" · 第{page}页" if page else ""
    return f"【{name} · 片段#{sequence + 1}{page_part}】"


def expand_parents(
    session: Session,
    evidence_chunks: Sequence[EvidenceChunk],
) -> list[ParentGroup]:
    """按融合/重排后的命中序展开父块，同父块多子块自动去重并保留最高分排名。"""
    if not evidence_chunks:
        return []

    # key 为 parent_id（若无父块则退化为子块自身 id），插入序即代表最高排名序。
    groups: dict[str, ParentGroup] = {}
    parent_ids_to_fetch: list[str] = []

    for hit in evidence_chunks:
        group_key = hit.parent_id or hit.chunk_id
        existing = groups.get(group_key)
        if existing is not None:
            existing.block.hit_child_ids.append(hit.chunk_id)
            existing.block.hit_child_seqs.append(hit.sequence)
            existing.matching_children.append(hit)
            continue

        if hit.parent_id:
            parent_ids_to_fetch.append(hit.parent_id)

        block = ContextBlock(
            block_id=group_key,
            parent_id=hit.parent_id,
            source_id=hit.source_id,
            knowledge_base_id=hit.knowledge_base_id,
            filename=hit.filename,
            sequence=hit.parent_sequence if hit.parent_sequence is not None else hit.sequence,
            # 默认先填子块内容兜底；若数据库存在父块，下方批量回填会替换为父块完整正文。
            content=hit.content,
            truncated=False,
            hit_child_ids=[hit.chunk_id],
            hit_child_seqs=[hit.sequence],
            page=hit.page,
            block_type=hit.block_type,
            locators=list(hit.locators),
            score=hit.score,
        )
        groups[group_key] = ParentGroup(block=block, matching_children=[hit])

    if parent_ids_to_fetch:
        # 单次 IN 查询批量回填所有父块正文与坐标元数据，避免循环 N+1 查询。
        parent_rows = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.id.in_(parent_ids_to_fetch))
        ).all()
        parents_by_id = {row.id: row for row in parent_rows}
        for group in groups.values():
            pid = group.block.parent_id
            if not pid:
                continue
            parent_row = parents_by_id.get(pid)
            if parent_row is not None and parent_row.content.strip():
                group.block.content = parent_row.content
                group.block.sequence = parent_row.sequence
                if parent_row.page is not None:
                    group.block.page = parent_row.page
                if parent_row.block_type is not None:
                    group.block.block_type = parent_row.block_type
                if isinstance(parent_row.locators, list) and parent_row.locators:
                    group.block.locators = list(parent_row.locators)

    return [g for g in groups.values() if g.block.content.strip()]


def merge_with_budget(
    parent_groups: Sequence[ParentGroup],
    *,
    budget_chars: int,
) -> tuple[list[ContextBlock], int]:
    """按排名贪心装入字符预算：完整父块装不下时优先回退为完整命中子块。"""
    if budget_chars <= 0 or not parent_groups:
        return [], 0

    chosen: list[ContextBlock] = []
    used = 0

    for group in parent_groups:
        block = group.block
        header = format_context_header(block.filename, block.sequence, block.page)
        separator = 1 if chosen else 0
        remain = budget_chars - used - separator
        # 连来源头和换行都装不下，结束合并
        if remain <= len(header) + 1:
            break
        avail = remain - len(header) - 1

        if len(block.content) <= avail:
            chosen.append(block)
            used += separator + len(header) + 1 + len(block.content)
            continue

        # 父块超出剩余预算：优先尝试放入排名最高的完整子块，避免粗暴腰斩代码/表格块
        fallback_added = False
        for child in group.matching_children:
            c_header = format_context_header(child.filename, child.sequence, child.page)
            c_avail = remain - len(c_header) - 1
            if c_avail > 0 and len(child.content) <= c_avail:
                chosen.append(
                    replace(
                        block,
                        block_id=child.chunk_id,
                        sequence=child.sequence,
                        content=child.content,
                        truncated=True,
                        page=child.page,
                        block_type=child.block_type,
                        locators=list(child.locators),
                    )
                )
                used += separator + len(c_header) + 1 + len(child.content)
                fallback_added = True
                break

        if fallback_added:
            continue

        # 若整条子块也放不下且预算还有实质空间（或尚未选入任何块），做安全尾部截断并终止
        if not chosen or avail >= 60:
            best_child = group.matching_children[0] if group.matching_children else None
            raw_text = best_child.content if best_child is not None else block.content
            clipped = raw_text[:avail]
            if clipped.strip():
                chosen.append(replace(block, content=clipped, truncated=True))
                used += separator + len(header) + 1 + len(clipped)
        break

    return chosen, used


def build_context_text(blocks: Sequence[ContextBlock]) -> str:
    """将预算筛选后的上下文块拼装为送入 LLM 的标准文本。"""
    parts: list[str] = []
    for blk in blocks:
        header = format_context_header(blk.filename, blk.sequence, blk.page)
        parts.append(f"{header}\n{blk.content}")
    return "\n".join(parts)


def allocate_dual_track_budget(
    *,
    total_budget_chars: int,
    has_graph: bool,
    graph_budget_ratio: float = 0.22,
) -> tuple[int, int]:
    """按 75%-80% 原文父块 + 20%-25% 图谱摘要规则分配双轨字符预算。

    当无图谱三元组时，将 100% 预算全部留给原文父块，避免浪费上下文窗口。
    """
    if total_budget_chars <= 0:
        return 0, 0
    if not has_graph:
        return total_budget_chars, 0
    clamped_ratio = max(0.20, min(0.25, float(graph_budget_ratio)))
    graph_budget = max(1, min(total_budget_chars, int(round(total_budget_chars * clamped_ratio))))
    text_budget = max(0, total_budget_chars - graph_budget)
    return text_budget, graph_budget


def build_graph_summary(
    triples: Sequence[Mapping[str, Any]],
    *,
    max_chars: int,
) -> tuple[str, list[dict[str, Any]], int]:
    """按关系权重降序格式化知识图谱三元组摘要，严格控制在 max_chars 以内。"""
    if max_chars <= 0 or not triples:
        return "", [], 0

    ordered = sorted(
        triples,
        key=lambda t: float(t.get("weight") or 0.0),
        reverse=True,
    )
    seen: set[tuple[str, str, str]] = set()
    lines: list[str] = []
    selected: list[dict[str, Any]] = []
    used = 0

    for item in ordered:
        src = str(item.get("source") or "").strip()
        rel = str(item.get("relation") or "").strip()
        dst = str(item.get("target") or "").strip()
        if not src or not rel or not dst:
            continue
        key = (src, rel, dst)
        if key in seen:
            continue
        seen.add(key)

        weight = float(item.get("weight") or 0.0)
        line = f"- {src} —[{rel}]→ {dst} (权重 {weight:.1f})"
        sep = 1 if lines else 0
        if used + sep + len(line) > max_chars:
            if not lines and max_chars >= 12:
                clipped = line[:max_chars].strip()
                if clipped:
                    lines.append(clipped)
                    selected.append(dict(item))
                    used = len(clipped)
            break
        lines.append(line)
        selected.append(dict(item))
        used += sep + len(line)

    summary = "\n".join(lines)
    return summary, selected, len(summary)
