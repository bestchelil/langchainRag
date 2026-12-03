"""Wiki link graph overview & ego subgraph builder (WeKnora wiki_page.go GetGraph parity)."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.wiki_store import extract_out_links
from backend.db.wiki_models import WikiPage


def _edge_sources_for_page(page: WikiPage) -> set[str]:
    doc_ids = {s for s in (page.source_refs or []) if isinstance(s, str) and s}
    for ref in page.evidence_refs or []:
        if isinstance(ref, dict):
            did = ref.get("document_id")
            if isinstance(did, str) and did:
                doc_ids.add(did)
    return doc_ids


def build_wiki_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    mode: str = "overview",
    center: str = "",
    depth: int = 2,
    types: list[str] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Compute overview top-N degree graph or center-slug ego BFS graph."""
    if mode not in {"overview", "ego"}:
        raise ValueError("mode must be 'overview' or 'ego'")
    depth = max(1, min(depth, 3))
    limit = max(1, min(limit, 300))

    all_pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    if types:
        type_set = {t.strip() for t in types if t.strip()}
        filtered_pages = [p for p in all_pages if p.page_type in type_set]
    else:
        filtered_pages = list(all_pages)

    by_slug = {p.slug: p for p in filtered_pages}
    if mode == "ego" and center not in by_slug:
        raise LookupError("Center wiki page not found")

    # Build directed link edges + document-summary->entity/concept provenance edges.
    edges_set: set[tuple[str, str, str]] = set()
    summary_by_doc: dict[str, str] = {}
    for p in filtered_pages:
        if p.page_type == "summary" and p.slug.startswith("summary/"):
            summary_by_doc[p.slug[len("summary/") :]] = p.slug

    for p in filtered_pages:
        outs = list(p.out_links or []) or extract_out_links(p.content, self_slug=p.slug)
        for target in outs:
            if target in by_slug and target != p.slug:
                edges_set.add((p.slug, target, "link"))
        if p.page_type in {"entity", "concept"}:
            for doc_id in _edge_sources_for_page(p):
                sum_slug = summary_by_doc.get(doc_id)
                if sum_slug and sum_slug in by_slug and sum_slug != p.slug:
                    edges_set.add((sum_slug, p.slug, "source"))

    out_deg: dict[str, int] = defaultdict(int)
    in_deg: dict[str, int] = defaultdict(int)
    adj: dict[str, list[str]] = defaultdict(list)
    for src, dst, _kind in sorted(edges_set):
        out_deg[src] += 1
        in_deg[dst] += 1
        adj[src].append(dst)
        adj[dst].append(src)

    degree = {slug: out_deg[slug] + in_deg[slug] for slug in by_slug}
    truncated = False

    if mode == "ego":
        selected_slugs: list[str] = [center]
        seen = {center}
        q: deque[tuple[str, int]] = deque([(center, 0)])
        while q:
            cur, d = q.popleft()
            if d >= depth:
                continue
            for nxt in sorted(dict.fromkeys(adj.get(cur, [])), key=lambda s: -degree.get(s, 0)):
                if nxt in seen:
                    continue
                if len(selected_slugs) >= limit:
                    truncated = True
                    break
                seen.add(nxt)
                selected_slugs.append(nxt)
                q.append((nxt, d + 1))
        selected_set = set(selected_slugs)
    else:
        ordered = sorted(
            filtered_pages,
            key=lambda p: (
                -degree.get(p.slug, 0),
                0 if p.page_type == "index" else (1 if p.page_type == "summary" else 2),
                p.title.lower(),
            ),
        )
        if len(ordered) > limit:
            truncated = True
            ordered = ordered[:limit]
        selected_set = {p.slug for p in ordered}

    nodes = [
        {
            "id": p.id,
            "slug": p.slug,
            "title": p.title,
            "page_type": p.page_type,
            "summary": p.summary or "",
            "status": p.status,
            "category_path": list(p.category_path or []),
            "degree": degree.get(p.slug, 0),
            "in_degree": in_deg.get(p.slug, 0),
            "out_degree": out_deg.get(p.slug, 0),
        }
        for p in filtered_pages
        if p.slug in selected_set
    ]
    edges = [
        {"source": src, "target": dst, "kind": kind}
        for src, dst, kind in sorted(edges_set)
        if src in selected_set and dst in selected_set
    ]
    return {
        "knowledge_base_id": knowledge_base_id,
        "mode": mode,
        "center": center,
        "depth": depth,
        "total_pages": len(filtered_pages),
        "truncated": truncated,
        "nodes": nodes,
        "edges": edges,
    }
