"""Auto-Wiki 健康自检（Lint）、断链修复与知识图谱视图构造。"""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.wiki.evidence import load_pages_evidence_refs
from backend.app.services.wiki.linkify import (
    extract_wiki_links,
    rebuild_kb_links,
    strip_broken_links,
)
from backend.db.wiki_models import WikiPage

_NESTED_WIKI_LINK_RE = re.compile(r"\[\[\[[^\n]{0,80}")


def compute_wiki_health(session: Session, *, knowledge_base_id: str) -> dict[str, Any]:
    """检查断链、畸形嵌套链、原始 JSON 截断页、真实孤立页面、stale 页面与缺失证据页面。"""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    if not pages:
        return {
            "total_pages": 0,
            "broken_links": [],
            "corrupted_links": [],
            "raw_json_pages": [],
            "short_pages": [],
            "orphan_pages": [],
            "stale_pages": [],
            "stale_evidence": [],
        }

    valid_slugs = {p.slug for p in pages}
    index_slugs = {p.slug for p in pages if p.page_type == "index"}
    refs_map = load_pages_evidence_refs(session, page_ids=[p.id for p in pages])

    broken_links: list[dict[str, str]] = []
    corrupted_links: list[dict[str, str]] = []
    raw_json_pages: list[str] = []
    short_pages: list[str] = []
    orphan_pages: list[str] = []
    stale_pages: list[str] = []
    stale_evidence: list[str] = []

    for p in pages:
        content = p.content or ""
        stripped = content.lstrip()
        if stripped.startswith("```json") or (p.summary or "").strip().startswith("```"):
            raw_json_pages.append(p.slug)
        if p.page_type != "index" and len(content.strip()) < 30:
            short_pages.append(p.slug)
        for m in _NESTED_WIKI_LINK_RE.finditer(content):
            corrupted_links.append({"slug": p.slug, "snippet": m.group(0)})
        for target in extract_wiki_links(content):
            if target not in valid_slugs:
                broken_links.append({"slug": p.slug, "target": target})
        # 排除 index 总览页及无效断链，准确识别正文中无有效交叉引用的孤儿页
        content_in = [s for s in (p.in_links or []) if s in valid_slugs and s not in index_slugs]
        content_out = [s for s in (p.out_links or []) if s in valid_slugs and s not in index_slugs]
        if p.page_type != "index" and not content_in and not content_out:
            orphan_pages.append(p.slug)
        if p.status == "stale":
            stale_pages.append(p.slug)
        _, chk_refs, _ = refs_map.get(p.id, ([], [], []))
        if p.page_type != "index" and not chk_refs:
            stale_evidence.append(p.slug)

    return {
        "total_pages": len(pages),
        "broken_links": broken_links,
        "corrupted_links": corrupted_links,
        "raw_json_pages": raw_json_pages,
        "short_pages": short_pages,
        "orphan_pages": orphan_pages,
        "stale_pages": stale_pages,
        "stale_evidence": stale_evidence,
    }


def repair_wiki_links(
    session: Session,
    *,
    knowledge_base_id: str,
) -> tuple[int, dict[str, Any]]:
    """移除断链并重新注入有效的双向内链，返回 (修改计数, 修复后健康报告)。"""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    valid_slugs = {p.slug for p in pages}
    fixed = 0
    for p in pages:
        cleaned = strip_broken_links(p.content, valid_slugs)
        if cleaned != p.content:
            p.content = cleaned
            p.last_edit_source = "lint_fix"
            fixed += 1

    fixed += rebuild_kb_links(session, knowledge_base_id=knowledge_base_id, apply_linkify=True)
    session.flush()
    health = compute_wiki_health(session, knowledge_base_id=knowledge_base_id)
    return fixed, health


def build_wiki_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    mode: str = "full",
    center: str | None = None,
    depth: int = 2,
    limit: int = 80,
) -> dict[str, Any]:
    """构建 Wiki 页面之间的内链关系图（对齐 frontend WikiGraphResponse）。"""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    by_slug = {p.slug: p for p in pages}
    max_nodes = max(1, min(limit, 200))

    if mode == "local" and center and center.strip() in by_slug:
        clamped_depth = max(1, min(depth, 4))
        visited: set[str] = {center.strip()}
        queue = deque([(center.strip(), 0)])
        while queue and len(visited) < max_nodes:
            cur_slug, d = queue.popleft()
            if d >= clamped_depth:
                continue
            cur_page = by_slug.get(cur_slug)
            if cur_page is None:
                continue
            neighbors = list(cur_page.out_links or []) + list(cur_page.in_links or [])
            for nb in neighbors:
                if nb in by_slug and nb not in visited:
                    visited.add(nb)
                    queue.append((nb, d + 1))
                    if len(visited) >= max_nodes:
                        break
        selected_pages = [by_slug[s] for s in visited]
    else:
        selected_pages = pages[:max_nodes]

    selected_slugs = {p.slug for p in selected_pages}
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str]] = set()
    degree: dict[str, int] = {p.slug: 0 for p in selected_pages}

    for p in selected_pages:
        for target in p.out_links or []:
            if target in selected_slugs and target != p.slug and (p.slug, target) not in seen_edges:
                seen_edges.add((p.slug, target))
                edges.append({"source": p.slug, "target": target, "weight": 1.0})
                degree[p.slug] = degree.get(p.slug, 0) + 1
                degree[target] = degree.get(target, 0) + 1

    nodes = [
        {
            "id": p.id,
            "slug": p.slug,
            "title": p.title,
            "page_type": p.page_type,
            "status": p.status,
            "degree": degree.get(p.slug, 0),
        }
        for p in selected_pages
    ]
    return {"mode": mode, "nodes": nodes, "edges": edges, "clusters": []}
