"""混合检索编排（docs/11）：

    子块层双路召回（dense 语义 + sparse BM25 字面）
      → 客户端 RRF 融合
      → 取 top_k 子块
      → 展开父块（按 parent_id 去重，MySQL 批量取回）
      → 字符预算贪心合并
      → v2 用剩余预算补充文档内一跳关系证据（可关闭）

为什么融合放在客户端而不是用 Milvus 原生 hybrid_search（docs/11 D4）：
召回验证模式下需要看到每一步的中间结果（双路分数、各自排名、RRF 分），
客户端实现全透明、可单测；生产化时可平替为原生 RRFRanker（附录 B）。
"""

from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from backend.app.config import Settings, get_settings
from backend.app.services import embedding_factory, multi_query, query_expansion
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument

_V2 = "structured-v2"
_MAX_RELATED_BLOCKS = 2
_MAX_RELATION_TARGETS = 16
_MAX_TARGET_VIEWS = 8
# Prefer explicit references over prose associations; never expand layout-only edges.
_RELATION_KINDS = ("number_ref_to", "back_ref_to", "lead_in_of")


def _v2_metadata(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict) and value.get("rule_version") == _V2:
        return value
    return None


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
    block_type: str | None = None  # 来源块类型（版面感知路径有值）
    page: int | None = None  # 来源页码（1-based）
    bbox: str | None = None  # 版面坐标（DB 已序列化为逗号分隔字符串）
    anchor_id: str | None = None
    source_metadata: dict | None = None
    matching_views: list[dict[str, Any]] = field(default_factory=list, repr=False)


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
            seen[pid].matching_views.append(child)
            continue
        seen[pid] = ParentBlock(
            parent_id=pid,
            document_id=child["document_id"],
            parent_seq=child["parent_seq"],
            content="",  # 待批量回填
            truncated=False,
            hit_child_seqs=[child["seq"]],
            matching_views=[child],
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
                block.block_type = row.block_type
                block.page = row.page
                block.bbox = row.bbox
                block.anchor_id = row.anchor_id
                block.source_metadata = row.source_metadata
                doc_ids.add(row.document_id)
    docs: dict[str, TechnicalDocument] = {}
    if doc_ids:
        docs = {
            d.id: d
            for d in session.scalars(
                select(TechnicalDocument).where(TechnicalDocument.id.in_(doc_ids))
            ).all()
        }
    for block in seen.values():
        doc = docs.get(block.document_id)
        block.filename = doc.filename if doc else None
        block.topic = doc.topic if doc else None

    # 保留有内容的父块（父块行被并发清理的极端情况直接跳过）
    return [b for b in seen.values() if b.content]


def _backfill_child_source(
    session: Session,
    children: list[dict[str, Any]],
) -> None:
    """Remove stale/partial hits by exact child ID, contents and current ready state.

    A SQL join observes child, parent and document in one statement. Never match
    by seq: a new generation may reuse seq with different IDs and source metadata.
    """
    if not children:
        return
    parent = aliased(DocumentChunk)
    rows = session.execute(
        select(DocumentChunk, parent.seq)
        .join(TechnicalDocument, TechnicalDocument.id == DocumentChunk.document_id)
        .join(parent, parent.id == DocumentChunk.parent_id)
        .where(
            DocumentChunk.id.in_([c.get("id") for c in children]),
            DocumentChunk.chunk_role == ChunkRole.child,
            parent.chunk_role == ChunkRole.parent,
            parent.document_id == DocumentChunk.document_id,
            TechnicalDocument.status == DocumentStatus.ready,
            TechnicalDocument.deleted_at.is_(None),
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).all()
    by_id = {row.id: (row, parent_seq) for row, parent_seq in rows}
    valid = []
    for child in children:
        child_id = child.get("id")
        if not isinstance(child_id, str):
            continue
        match = by_id.get(child_id)
        if match is None:
            continue
        row, parent_seq = match
        expected = {
            "document_id": row.document_id,
            "seq": row.seq,
            "parent_id": row.parent_id,
            "parent_seq": parent_seq,
            "content": row.content,
        }
        if any(child.get(key) != value for key, value in expected.items()):
            continue
        for key in ("block_type", "page", "bbox", "anchor_id", "source_metadata"):
            child[key] = getattr(row, key)
        valid.append(child)
    children[:] = valid


def merge_with_budget(
    parents: list[ParentBlock],
    *,
    budget_chars: int,
) -> tuple[list[ParentBlock], int]:
    """按排名合并：结构化父块装不下时用完整的命中子块；旧父块维持截断逻辑。

    返回 (入选父块列表, 实际字符数)。实际字符数含来源头（【文件名 · 父块#n】换行），
    与 build_context_text 的拼装格式一致，保证「预算」约束的就是最终产物本身。
    """
    chosen: list[ParentBlock] = []
    used = 0
    # Count inter-block separators for v2 without changing legacy-only truncation.
    count_separators = any(_v2_metadata(b.source_metadata) is not None for b in parents)
    for block in parents:
        header = _context_header(block)
        separator = int(count_separators and bool(chosen))
        remain = budget_chars - used - separator
        if remain <= len(header) + 1:  # 连来源头都放不下，终止
            break
        avail = remain - len(header) - 1  # -1 是块间换行
        if len(block.content) <= avail:
            chosen.append(block)
            used += separator + len(header) + 1 + len(block.content)
        elif block.source_metadata is not None:
            # Never cut a structured block by raw character count. Prefer the
            # highest-ranked complete retrieval view that fits the remaining budget.
            for view in block.matching_views:
                metadata = view.get("source_metadata")
                if metadata is None:
                    continue
                excerpt = replace(
                    block, content=view["content"], truncated=True,
                    page=view.get("page"), bbox=view.get("bbox"), source_metadata=metadata,
                )
                if _v2_metadata(metadata) is not None:
                    # For a v2 fallback only the rendered child may seed relations.
                    excerpt = replace(
                        excerpt, matching_views=[view], hit_child_seqs=[view["seq"]],
                        block_type=view.get("block_type"), anchor_id=view.get("anchor_id"),
                    )
                cost = len(_context_header(excerpt)) + 1 + len(excerpt.content)
                if cost <= remain:
                    chosen.append(excerpt)
                    used += separator + cost
                    break
        else:
            chosen.append(replace(block, content=block.content[:avail], truncated=True))
            used = budget_chars
            break  # 保持旧链路的贪心截断行为
    return chosen, used


@dataclass(frozen=True)
class _RelationTarget:
    origin: ParentBlock
    hit: dict[str, Any]
    edge: dict[str, Any]


def _relation_targets(
    primary: list[ParentBlock],
) -> dict[tuple[str, str], _RelationTarget]:
    shown: set[tuple[str, str]] = set()
    for block in primary:
        meta = _v2_metadata(block.source_metadata)
        if meta is None:
            continue
        # Only a full parent guarantees complete coverage of its atoms. A
        # fallback may show just one fragment, handled by exact child ID below.
        atom_ids = None if block.truncated else meta.get("atom_ids")
        if isinstance(atom_ids, list):
            shown.update((block.document_id, aid) for aid in atom_ids if isinstance(aid, str))

    targets: dict[tuple[str, str], _RelationTarget] = {}
    # Only original, already-budgeted context blocks seed the one hop. Prioritize
    # edge semantics before applying the cap, retaining hit order within a kind.
    for kind in _RELATION_KINDS:
        for block in primary:
            if _v2_metadata(block.source_metadata) is None:
                continue
            for hit in block.matching_views:
                meta = _v2_metadata(hit.get("source_metadata"))
                if meta is None or hit.get("document_id") != block.document_id:
                    continue
                atom_id = meta.get("atom_id")
                edges = meta.get("relations")
                if not isinstance(atom_id, str) or not atom_id or not isinstance(edges, list):
                    continue
                for edge in edges:
                    if not isinstance(edge, dict) or edge.get("kind") != kind:
                        continue
                    src, dst = edge.get("source_id"), edge.get("target_id")
                    if src == atom_id:
                        opposite = dst
                    elif dst == atom_id:
                        opposite = src
                    else:
                        continue  # not incident to this exact hit
                    if not isinstance(opposite, str) or not opposite or opposite == atom_id:
                        continue
                    key = (block.document_id, opposite)
                    if key in shown or key in targets:
                        continue
                    targets[key] = _RelationTarget(block, hit, edge)
                    if len(targets) == _MAX_RELATION_TARGETS:
                        return targets
    return targets


def _related_views(
    session: Session, keys: list[tuple[str, str]],
) -> dict[tuple[str, str], list[tuple[DocumentChunk, int]]]:
    """One batched, indexed lookup; bound the child views materialized per atom."""
    parent = aliased(DocumentChunk)
    strategy = DocumentChunk.source_metadata["strategy"].as_string()
    children = (
        select(
            DocumentChunk,
            parent.seq.label("related_parent_seq"),
            func.row_number().over(
                partition_by=(DocumentChunk.document_id, DocumentChunk.atom_id),
                order_by=(DocumentChunk.seq, DocumentChunk.id),
            ).label("candidate_rank"),
        )
        .join(TechnicalDocument, TechnicalDocument.id == DocumentChunk.document_id)
        .join(parent, parent.id == DocumentChunk.parent_id)
        .where(
            tuple_(DocumentChunk.document_id, DocumentChunk.atom_id).in_(keys),
            DocumentChunk.chunk_role == ChunkRole.child,
            parent.chunk_role == ChunkRole.parent,
            parent.document_id == DocumentChunk.document_id,
            TechnicalDocument.status == DocumentStatus.ready,
            TechnicalDocument.deleted_at.is_(None),
            DocumentChunk.source_metadata["rule_version"].as_string() == _V2,
            DocumentChunk.source_metadata["atom_id"].as_string() == DocumentChunk.atom_id,
            or_(
                DocumentChunk.block_type.is_(None),
                DocumentChunk.block_type.not_in(("heading", "title")),
            ),
            or_(
                strategy.is_(None),
                strategy.not_in(("title_only", "heading_only", "section_title")),
            ),
            func.length(func.trim(DocumentChunk.content)) > 0,
        )
        .subquery()
    )
    child = aliased(DocumentChunk, children)
    rows = session.execute(
        select(child, children.c.related_parent_seq)
        .where(children.c.candidate_rank <= _MAX_TARGET_VIEWS)
        .order_by(children.c.candidate_rank)
        .execution_options(populate_existing=True)
    )
    result: dict[tuple[str, str], list[tuple[DocumentChunk, int]]] = {}
    for row, parent_seq in rows:
        meta = _v2_metadata(row.source_metadata)
        if meta is None or not row.atom_id or meta.get("atom_id") != row.atom_id:
            continue
        if row.block_type in {"heading", "title"} or meta.get("strategy") in {
            "title_only", "heading_only", "section_title",
        }:
            continue
        if row.parent_id and row.content.strip():
            result.setdefault((row.document_id, row.atom_id), []).append((row, parent_seq))
    return result


def _expand_relations(
    session: Session,
    primary: list[ParentBlock],
    *,
    budget_chars: int,
) -> tuple[list[ParentBlock], int]:
    if budget_chars <= 0:
        return [], 0
    targets = _relation_targets(primary)
    if not targets:
        return [], 0
    views = _related_views(session, list(targets))
    displayed_children = {
        view["id"] for block in primary if block.truncated for view in block.matching_views
        if "id" in view
    }
    related: list[ParentBlock] = []
    related_parents: set[str] = set()
    used = 0
    for key, target in targets.items():
        for child, parent_seq in views.get(key, []):
            if not child.parent_id or child.id in displayed_children:
                continue
            # Only one extra excerpt per parent reference. A primary fallback
            # can share that reference if the linked child itself wasn't shown.
            if child.parent_id in related_parents:
                continue
            metadata = {
                **(child.source_metadata or {}),
                "relation_expansion": {
                    "hit_child_id": target.hit["id"],
                    "hit_child_seq": target.hit["seq"],
                    "hit_atom_id": target.hit["source_metadata"]["atom_id"],
                    "related_child_id": child.id,
                    "related_child_seq": child.seq,
                    "edge": {k: target.edge.get(k) for k in (
                        "source_id", "target_id", "kind", "evidence",
                    )},
                },
            }
            # Use the exact linked child excerpt, not an unrelated title or a
            # neighboring parent window. It is evidence, not a fresh vector hit.
            block = ParentBlock(
                parent_id=child.parent_id,
                document_id=child.document_id,
                parent_seq=parent_seq,
                content=child.content,
                truncated=True,
                filename=target.origin.filename,
                topic=target.origin.topic,
                block_type=child.block_type,
                page=child.page,
                bbox=child.bbox,
                anchor_id=child.anchor_id,
                source_metadata=metadata,
            )
            cost = len(_context_header(block)) + 2 + len(block.content)
            if cost <= budget_chars - used:
                related.append(block)
                related_parents.add(child.parent_id)
                used += cost
                break
        if len(related) == _MAX_RELATED_BLOCKS:
            break
    return related, used


def _context_header(block: ParentBlock) -> str:
    name = block.filename or "关联文档已删除"
    page_part = f" · 第{block.page}页" if block.page else ""
    return f"【{name} · 父块#{block.parent_seq + 1}{page_part}】"


def build_context_text(parents: list[ParentBlock]) -> str:
    """把入选父块拼成单一上下文文本（下一阶段直接作为 LLM 的检索上下文）。"""
    return "\n".join(f"{_context_header(p)}\n{p.content}" for p in parents)


def protect_dense_head(fused: list[dict[str, Any]], *, top_k: int) -> list[dict[str, Any]]:
    """Keep the two leading valid dense candidates in the cut, preserving the RRF head.

    Promote only missing dense leaders into the tail of the selected window.
    Keep the raw RRF score intact and leave the original list unmodified.
    """
    if top_k < 3 or len(fused) <= top_k:
        return fused
    leaders = sorted((row for row in fused if row.get("dense_rank") is not None),
                     key=lambda row: row["dense_rank"])[:2]
    protected = {row["id"] for row in leaders}
    selected = {row["id"] for row in fused[:top_k]}
    missing = [row for row in leaders if row["id"] not in selected]
    if not missing:
        return fused
    # Replace only the lowest RRF-ranked non-protected rows in the window.
    eligible = [row["id"] for row in reversed(fused[:top_k]) if row["id"] not in protected]
    tail = set(eligible[:len(missing)])
    promoted = {row["id"] for row in missing}
    kept = [row for row in fused[:top_k] if row["id"] not in tail]
    rest = [row for row in fused if row["id"] not in promoted and
            (row["id"] not in selected or row["id"] in tail)]
    return [{**row, "rank": rank} for rank, row in enumerate(kept + missing + rest, 1)]


def _fuse_multi_query(
    query_text: str,
    embedder: Any,
    recall_k: int,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Multi-Query 扩充 + 加权 RRF 融合（docs/25）。

    原 query(权重 1.0) + K 改写(权重 multi_query_weight) 每路 dense+sparse → 加权 RRF。
    改写失败/空 → 回退原 query 单路 rrf_fuse。不做 backfill（由调用方统一做）。
    """
    rewrites = multi_query.generate_rewrites(query_text, settings.multi_query_k, settings)
    queries = [query_text] + [r for r in rewrites if r and r != query_text]
    if len(queries) == 1:
        dense = dense_search(embedder.embed_query(query_text), recall_k, settings=settings)
        sparse = sparse_search(tokenize_zh(query_text), recall_k, settings=settings)
        return rrf_fuse(dense, sparse, k=settings.retrieval_rrf_k)
    paths: list[tuple[list[dict[str, Any]], list[dict[str, Any]], float]] = []
    for i, q in enumerate(queries):
        weight = 1.0 if i == 0 else settings.multi_query_weight
        dense = dense_search(embedder.embed_query(q), recall_k, settings=settings)
        sparse = sparse_search(tokenize_zh(q), recall_k, settings=settings)
        paths.append((dense, sparse, weight))
    return multi_query.rrf_fuse_weighted(paths, base_k=settings.retrieval_rrf_k)


def hybrid_retrieve(
    session: Session,
    query_text: str,
    *,
    top_k: int = 5,
    settings: Settings | None = None,
) -> RetrievalResult:
    """五步编排：双路召回 → RRF 融合 → top 子块 → 展开父块 → 预算合并。"""
    settings = settings or get_settings()
    embedder = embedding_factory.create_embedding(settings)
    recall_k = max(settings.retrieval_recall_k, top_k)  # 每路至少召回 top_k，小库场景兜底

    # ① 双路召回（每路各 recall_k 条）+ ② 融合
    if settings.retrieval_multi_query_enabled:
        # Multi-Query 扩充 + 加权 RRF（docs/25）：原 query + K 改写多路融合，不做窄化。
        fused = _fuse_multi_query(query_text, embedder, recall_k, settings)
    else:
        # 查询侧标识符扩展（方案C）：dense 用原问题保语义，sparse 用「原问题+标识符」补字面召回。
        sparse_query = query_text
        if settings.retrieval_query_expansion_enabled:
            sparse_query = query_expansion.expand_query_identifiers(query_text, settings)
        query_vector = embedder.embed_query(query_text)
        dense_hits = dense_search(query_vector, recall_k, settings=settings)
        sparse_hits = sparse_search(tokenize_zh(sparse_query), recall_k, settings=settings)
        fused = rrf_fuse(dense_hits, sparse_hits, k=settings.retrieval_rrf_k)

    # Validate before selecting top_k so stale candidates cannot displace valid hits.
    _backfill_child_source(session, fused)
    if settings.retrieval_dense_head_protection_enabled:
        fused = protect_dense_head(fused, top_k=top_k)
    top_children = fused[:top_k]

    # ④ 展开父块（排名序） + ⑤ 预算合并
    parents = _expand_parents(session, top_children)
    context_blocks, context_chars = merge_with_budget(
        parents, budget_chars=settings.retrieval_budget_chars
    )

    if settings.retrieval_relation_expansion_enabled:
        related, related_chars = _expand_relations(
            session, context_blocks, budget_chars=settings.retrieval_budget_chars - context_chars
        )
        context_blocks.extend(related)
        context_chars += related_chars

    return RetrievalResult(
        sources=top_children,
        context_blocks=context_blocks,
        context_chars=context_chars,
        budget_chars=settings.retrieval_budget_chars,
    )
