"""混合检索编排（docs/11）：

    子块层双路召回（dense 语义 + sparse BM25 字面）
      → 客户端 RRF 融合
      → 取 top_k 子块
      → 展开父块（按 parent_id 去重，MySQL 批量取回）
      → 字符预算贪心合并

为什么融合放在客户端而不是用 Milvus 原生 hybrid_search（docs/11 D4）：
召回验证模式下需要看到每一步的中间结果（双路分数、各自排名、RRF 分），
客户端实现全透明、可单测；生产化时可平替为原生 RRFRanker（附录 B）。
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services import embedding_factory
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.db.models import ChunkRole, DocumentChunk, PolicyDocument


@dataclass
class ParentBlock:
    """一个入选上下文的父块（含截断信息）。"""

    parent_id: str
    document_id: str
    parent_seq: int
    content: str  # 可能被预算截断
    truncated: bool
    filename: str | None = None
    topic: str | None = None
    hit_child_seqs: list[int] = field(default_factory=list)  # 该父块下命中的子块序号


@dataclass
class RetrievalResult:
    """一次混合检索的完整产物。sources 子块级（展示用），context 父块级（喂模型用）。"""

    sources: list[dict[str, Any]]  # 融合排名后的 top 子块（含双路明细）
    context_blocks: list[ParentBlock]  # 按融合排名排序、预算截断后的父块
    context_chars: int  # 合并后实际字符数（含来源头）
    budget_chars: int


def rrf_fuse(
    dense_hits: list[dict[str, Any]],
    sparse_hits: list[dict[str, Any]],
    *,
    k: int = 60,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion：score(d) = Σ_path 1/(k + rank)。

    rank 从 1 起计（列表中的名次）；两路命中同一子块时分数叠加——
    「语义与字面都说相关」的块天然排前，这正是混合检索的收益来源。
    输出按融合分降序；每条带 dense/sparse 两路的原始分数与名次（缺路为 None）。
    """
    by_id: dict[str, dict[str, Any]] = {}

    def _absorb(hits: list[dict[str, Any]], path: str) -> None:
        for rank0, hit in enumerate(hits):
            row = by_id.setdefault(
                hit["id"],
                {
                    **hit,
                    "dense_score": None,
                    "dense_rank": None,
                    "sparse_score": None,
                    "sparse_rank": None,
                    "rrf_score": 0.0,
                },
            )
            row[f"{path}_score"] = hit["score"]
            row[f"{path}_rank"] = rank0 + 1
            row["rrf_score"] += 1.0 / (k + rank0 + 1)

    _absorb(dense_hits, "dense")
    _absorb(sparse_hits, "sparse")

    fused = sorted(by_id.values(), key=lambda r: -r["rrf_score"])
    for rank, row in enumerate(fused):
        row["rank"] = rank + 1
    return fused


def _expand_parents(
    session: Session,
    ranked_children: list[dict[str, Any]],
) -> list[ParentBlock]:
    """按融合排名展开父块：同父块多子块只保留排名最高的代表，父块按代表排名排序。"""
    seen: dict[str, ParentBlock] = {}  # parent_id -> block，插入序即排名序
    for child in ranked_children:
        pid = child["parent_id"]
        if pid in seen:
            seen[pid].hit_child_seqs.append(child["seq"])
            continue
        seen[pid] = ParentBlock(
            parent_id=pid,
            document_id=child["document_id"],
            parent_seq=child["parent_seq"],
            content="",  # 待批量回填
            truncated=False,
            hit_child_seqs=[child["seq"]],
        )

    # 批量取父块内容与文档元信息（两次 IN 查询，避免 N+1）
    parent_ids = list(seen.keys())
    doc_ids: set[str] = set()
    if parent_ids:
        for row in session.scalars(
            select(DocumentChunk).where(
                DocumentChunk.id.in_(parent_ids),
                DocumentChunk.chunk_role == ChunkRole.parent,
            )
        ):
            block = seen.get(row.id)
            if block is not None:
                block.content = row.content
                doc_ids.add(row.document_id)
    docs: dict[str, PolicyDocument] = {}
    if doc_ids:
        docs = {
            d.id: d
            for d in session.scalars(
                select(PolicyDocument).where(PolicyDocument.id.in_(doc_ids))
            ).all()
        }
    for block in seen.values():
        doc = docs.get(block.document_id)
        block.filename = doc.filename if doc else None
        block.topic = doc.topic if doc else None

    # 保留有内容的父块（父块行被并发清理的极端情况直接跳过）
    return [b for b in seen.values() if b.content]


def merge_with_budget(
    parents: list[ParentBlock],
    *,
    budget_chars: int,
) -> tuple[list[ParentBlock], int]:
    """预算合并（D7）：按排名贪心装填；装不下的父块截断取剩余额度后停止。

    返回 (入选父块列表, 实际字符数)。实际字符数含来源头（【文件名 · 父块#n】换行），
    与 build_context_text 的拼装格式一致，保证「预算」约束的就是最终产物本身。
    """
    chosen: list[ParentBlock] = []
    used = 0
    for block in parents:
        header = _context_header(block)
        remain = budget_chars - used
        if remain <= len(header) + 1:  # 连来源头都放不下，终止
            break
        avail = remain - len(header) - 1  # -1 是块间换行
        if len(block.content) <= avail:
            chosen.append(block)
            used += len(header) + 1 + len(block.content)
        else:
            block.content = block.content[:avail]
            block.truncated = True
            chosen.append(block)
            used = budget_chars
            break  # 预算装满即停（D7：不跳过低排名继续装）
    return chosen, used


def _context_header(block: ParentBlock) -> str:
    name = block.filename or "关联文档已删除"
    return f"【{name} · 父块#{block.parent_seq + 1}】"


def build_context_text(parents: list[ParentBlock]) -> str:
    """把入选父块拼成单一上下文文本（下一阶段直接作为 LLM 的检索上下文）。"""
    return "\n".join(f"{_context_header(p)}\n{p.content}" for p in parents)


def hybrid_retrieve(
    session: Session,
    query_text: str,
    *,
    top_k: int = 5,
    settings: Settings | None = None,
) -> RetrievalResult:
    """五步编排：双路召回 → RRF 融合 → top 子块 → 展开父块 → 预算合并。"""
    settings = settings or get_settings()

    # ① 双路召回（每路各 recall_k 条；向量只 embed 一次，两路复用同一问题文本）
    embedder = embedding_factory.create_embedding(settings)
    query_vector = embedder.embed_query(query_text)
    recall_k = max(settings.retrieval_recall_k, top_k)  # 每路至少召回 top_k，小库场景兜底
    dense_hits = dense_search(query_vector, recall_k, settings=settings)
    sparse_hits = sparse_search(tokenize_zh(query_text), recall_k, settings=settings)

    # ② 融合 + ③ 取 top 子块
    fused = rrf_fuse(dense_hits, sparse_hits, k=settings.retrieval_rrf_k)
    top_children = fused[:top_k]

    # ④ 展开父块（排名序） + ⑤ 预算合并
    parents = _expand_parents(session, top_children)
    context_blocks, context_chars = merge_with_budget(
        parents, budget_chars=settings.retrieval_budget_chars
    )

    return RetrievalResult(
        sources=top_children,
        context_blocks=context_blocks,
        context_chars=context_chars,
        budget_chars=settings.retrieval_budget_chars,
    )
