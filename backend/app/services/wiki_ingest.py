"""WeKnora-aligned Wiki ingest: legacy compatible + two-pass chunk-cited pipeline."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html import escape as xml_escape
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app.services.wiki_evidence_repository import load_source_evidence
from backend.app.services.wiki_generate import generate_drafts
from backend.app.services.wiki_linkify import LinkRef, linkify_content
from backend.app.services.wiki_prompts import (
    CANDIDATE_SLUG_PROMPT,
    CHUNK_CITATION_PROMPT,
    DEDUP_PROMPT,
    GRANULARITY_GUIDANCE,
    PAGE_MODIFY_PROMPT,
    SUMMARY_PROMPT,
    TAXONOMY_PLAN_PROMPT,
)
from backend.app.services.wiki_store import (
    WikiConflictError,
    WikiShrinkGuardError,
    compute_folder_category_path,
    edit_page,
    ensure_folder_chain,
    prune_empty_folders,
    rebuild_kb_in_links,
)
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiFolder, WikiPage

_INLINE_CHUNK_HANDLE_RE = re.compile(r"\s*\[c\d{2,5}\]")
_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
_MAX_CHUNK_BATCH_CHARS = 8000
_MAX_REDUCE_EVIDENCE_CHARS = 12000


@dataclass(frozen=True)
class WikiIngestSummary:
    created_pages: int
    updated_pages: int
    linkified_pages: int


@dataclass(frozen=True)
class WikiTwoPassSummary:
    summary_pages: int
    created_pages: int
    updated_pages: int
    deferred_pages: int
    folders_assigned: int
    linkified_pages: int


@dataclass
class _CandidateItem:
    page_type: str
    name: str
    slug: str
    aliases: list[str]
    description: str
    details: str
    cited_chunk_ids: list[str] = field(default_factory=list)


class _SlugHandleCodec:
    """Escape complex slugs behind stable ref-N handles during LLM page generation."""

    def __init__(self, slugs: list[str]) -> None:
        self._slug_to_handle: dict[str, str] = {}
        self._handle_to_slug: dict[str, str] = {}
        for idx, slug in enumerate(dict.fromkeys(slugs), start=1):
            handle = f"ref-{idx}"
            self._slug_to_handle[slug] = handle
            self._handle_to_slug[handle] = slug

    def handle_for(self, slug: str) -> str:
        return self._slug_to_handle.get(slug, slug)

    def encode_content(self, text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            slug = match.group(1).strip()
            label = match.group(2)
            encoded = self._slug_to_handle.get(slug, slug)
            return f"[[{encoded}|{label}]]" if label else f"[[{encoded}]]"

        return _WIKI_LINK_RE.sub(_repl, text)

    def decode_content(self, text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            token = match.group(1).strip()
            label = match.group(2)
            decoded = self._handle_to_slug.get(token, token)
            return f"[[{decoded}|{label}]]" if label else f"[[{decoded}]]"

        return _WIKI_LINK_RE.sub(_repl, text)


def _slugify(title: str, prefix: str = "") -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title.strip().lower()).strip("-")
    base = cleaned[:180] or "topic"
    if prefix and not base.startswith(f"{prefix}/"):
        return f"{prefix}/{base}"[:250]
    return base[:250]


def _normalize_slug(raw_slug: str, name: str, page_type: str) -> str:
    candidate = (raw_slug or "").strip().lower()
    candidate = re.sub(r"[^a-z0-9\u4e00-\u9fff/_-]+", "-", candidate).strip("-/")
    if not candidate:
        return _slugify(name, prefix=page_type)
    if page_type in {"entity", "concept"} and not (
        candidate.startswith("entity/") or candidate.startswith("concept/")
    ):
        return f"{page_type}/{candidate}"[:250]
    return candidate[:250]


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip()
    return text


def _parse_json_object(raw: str) -> dict[str, Any]:
    cleaned = _strip_json_fences(raw)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(cleaned[start : end + 1])
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                pass
    return {}


def _strip_inline_chunk_handles(text: str) -> str:
    return _INLINE_CHUNK_HANDLE_RE.sub("", text or "").strip()


def _split_summary_line(raw: str) -> tuple[str, str]:
    lines = (raw or "").strip().splitlines()
    if not lines:
        return "", ""
    first = lines[0].strip()
    if first.upper().startswith("SUMMARY:"):
        summary = first[8:].strip()[:500]
        body = "\n".join(lines[1:]).lstrip()
        return summary, body or raw.strip()
    return "", (raw or "").strip()


def _bigrams(text: str) -> set[str]:
    norm = re.sub(r"\s+", "", text.lower())
    if len(norm) <= 1:
        return {norm} if norm else set()
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def _surface_similarity(a: str, b: str) -> float:
    la, lb = a.strip().lower(), b.strip().lower()
    if not la or not lb:
        return 0.0
    if la == lb:
        return 1.0
    if len(la) >= 2 and len(lb) >= 2 and (la in lb or lb in la):
        return 0.8
    ba, bb = _bigrams(la), _bigrams(lb)
    if not ba or not bb:
        return 0.0
    return 2.0 * len(ba & bb) / (len(ba) + len(bb))


def clean_dead_links(session: Session, knowledge_base_id: str) -> int:
    """Remove [[missing]] or [[missing|label]] references pointing outside existing pages."""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    known = {p.slug for p in pages}
    changed_count = 0
    for page in pages:
        def _clean(match: re.Match[str], *, own_slug: str = page.slug) -> str:
            target = match.group(1).strip()
            label = match.group(2)
            if target in known and target != own_slug:
                return match.group(0)
            return (label or target).strip()

        updated = _WIKI_LINK_RE.sub(_clean, page.content)
        if updated != page.content:
            page.content = updated
            changed_count += 1
    session.flush()
    return changed_count


def rebuild_index_page(session: Session, knowledge_base_id: str) -> WikiPage | None:
    """Rebuild structured index page organized by WikiFolder tree and summaries."""
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    content_pages = [p for p in pages if p.slug != "index" and p.page_type != "index"]
    if not content_pages:
        return None

    folders = list(
        session.scalars(
            select(WikiFolder)
            .where(WikiFolder.knowledge_base_id == knowledge_base_id)
            .order_by(WikiFolder.depth, WikiFolder.name)
        ).all()
    )
    folder_by_id = {f.id: f for f in folders}

    grouped: dict[str, list[WikiPage]] = defaultdict(list)
    summaries: list[WikiPage] = []
    unfiled: list[WikiPage] = []
    for p in sorted(content_pages, key=lambda x: x.title.lower()):
        if p.page_type == "summary":
            summaries.append(p)
        elif p.folder_id and p.folder_id in folder_by_id:
            grouped[p.folder_id].append(p)
        else:
            unfiled.append(p)

    lines = ["# Knowledge Base Index", ""]
    if folders:
        lines.append("## Categories")
        for folder in folders:
            folder_pages = grouped.get(folder.id, [])
            if not folder_pages:
                continue
            heading_prefix = "#" * min(folder.depth + 2, 5)
            lines.append(f"{heading_prefix} {folder.name}")
            for p in folder_pages:
                desc = f" — {p.summary}" if p.summary else ""
                lines.append(f"- [[{p.slug}|{p.title}]]{desc}")
            lines.append("")

    if unfiled:
        lines.append("## Topics")
        for p in unfiled:
            desc = f" — {p.summary}" if p.summary else ""
            lines.append(f"- [[{p.slug}|{p.title}]]{desc}")
        lines.append("")

    if summaries:
        lines.append("## Document Summaries")
        for p in summaries:
            desc = f" — {p.summary}" if p.summary else ""
            lines.append(f"- [[{p.slug}|{p.title}]]{desc}")
        lines.append("")

    index_body = "\n".join(lines).strip() + "\n"
    existing = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == "index",
        )
    )
    all_ev: list[dict[str, str]] = []
    seen_ev: set[str] = set()
    for p in content_pages:
        for ref in p.evidence_refs or []:
            if isinstance(ref, dict) and ref.get("chunk_id") and ref["chunk_id"] not in seen_ev:
                seen_ev.add(ref["chunk_id"])
                all_ev.append(
                    {"chunk_id": ref["chunk_id"], "document_id": ref.get("document_id", "")}
                )
    if existing is None:
        page = WikiPage(
            knowledge_base_id=knowledge_base_id,
            slug="index",
            title="Knowledge Base Index",
            page_type="index",
            summary=f"Directory covering {len(content_pages)} wiki pages.",
            content=index_body,
            version=1,
            evidence_refs=all_ev[:50],
            status="draft",
            human_edited=False,
            last_edit_source="pipeline",
        )
        session.add(page)
        session.flush()
        return page

    edit_page(
        session,
        page_id=existing.id,
        knowledge_base_id=knowledge_base_id,
        expected_version=existing.version,
        title=existing.title,
        content=index_body,
        summary=f"Directory covering {len(content_pages)} wiki pages.",
        evidence_refs=all_ev[:50],
        is_human=False,
        allow_shrink=True,
    )
    return existing


def _finalize_wiki_kb(session: Session, knowledge_base_id: str) -> int:
    clean_dead_links(session, knowledge_base_id)
    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    refs: list[LinkRef] = []
    for p in pages:
        if p.slug == "index" or p.page_type == "index":
            continue
        refs.append(LinkRef(slug=p.slug, match_text=p.title))
        for alias in p.aliases or []:
            if isinstance(alias, str) and alias.strip():
                refs.append(LinkRef(slug=p.slug, match_text=alias.strip()))

    linkified = 0
    for page in pages:
        if page.slug == "index" or page.page_type == "index":
            continue
        new_content, changed = linkify_content(page.content, refs, self_slug=page.slug)
        if changed:
            try:
                edit_page(
                    session,
                    page_id=page.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=page.version,
                    title=page.title,
                    content=new_content,
                    is_human=False,
                )
                linkified += 1
            except (WikiConflictError, WikiShrinkGuardError):
                pass
    rebuild_index_page(session, knowledge_base_id)
    rebuild_kb_in_links(session, knowledge_base_id)
    prune_empty_folders(session, knowledge_base_id)
    session.flush()
    return linkified


def retract_source_from_wiki(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
) -> dict[str, int]:
    """Remove summary page and source/chunk citations belonging to a deleted source."""
    if session.get_bind() is None:
        return {"deleted_pages": 0, "updated_pages": 0}
    conn_insp = inspect(session.connection())
    if not conn_insp.has_table("wiki_page"):
        return {"deleted_pages": 0, "updated_pages": 0}

    deleted_pages = 0
    updated_pages = 0

    pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    source_chunk_ids = set(
        session.scalars(
            select(KnowledgeChunk.id).where(KnowledgeChunk.source_id == source_id)
        ).all()
    )

    for page in pages:
        if page.slug == f"summary/{source_id}" or page.slug == f"summary-{source_id}":
            session.delete(page)
            deleted_pages += 1
            continue
        if page.slug == "index":
            continue

        old_ev = list(page.evidence_refs or [])
        old_src_refs = list(page.source_refs or [])
        old_chunk_refs = list(page.chunk_refs or [])

        new_ev = [
            ref
            for ref in old_ev
            if isinstance(ref, dict)
            and ref.get("document_id") != source_id
            and ref.get("chunk_id") not in source_chunk_ids
        ]
        new_src_refs = [s for s in old_src_refs if s != source_id]
        new_chunk_refs = [cid for cid in old_chunk_refs if cid not in source_chunk_ids]

        if new_ev != old_ev or new_src_refs != old_src_refs or new_chunk_refs != old_chunk_refs:
            if not new_ev and not new_src_refs and not page.human_edited:
                session.delete(page)
                deleted_pages += 1
            else:
                page.evidence_refs = new_ev
                page.source_refs = new_src_refs
                page.chunk_refs = new_chunk_refs
                updated_pages += 1

    session.flush()
    clean_dead_links(session, knowledge_base_id)
    rebuild_index_page(session, knowledge_base_id)
    rebuild_kb_in_links(session, knowledge_base_id)
    if conn_insp.has_table("wiki_folder"):
        prune_empty_folders(session, knowledge_base_id)
    session.flush()
    return {"deleted_pages": deleted_pages, "updated_pages": updated_pages}


async def _dedup_candidates(
    session: Session,
    *,
    knowledge_base_id: str,
    candidates: list[_CandidateItem],
    invoke_fn: Callable[[str], Awaitable[str]],
) -> list[_CandidateItem]:
    existing_pages = list(
        session.scalars(
            select(WikiPage).where(
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.page_type.in_(["entity", "concept"]),
            )
        ).all()
    )
    if not existing_pages or not candidates:
        return candidates

    slug_map: dict[str, WikiPage] = {p.slug: p for p in existing_pages}
    dedup_queries: list[dict[str, Any]] = []
    for item in candidates:
        names_a = [item.name, *item.aliases]
        matches = []
        for page in existing_pages:
            if page.page_type != item.page_type or page.slug == item.slug:
                continue
            names_b = [page.title, *(page.aliases or [])]
            best = max(
                (_surface_similarity(na, nb) for na in names_a for nb in names_b),
                default=0.0,
            )
            if best >= 0.45:
                matches.append((best, page))
        if matches:
            matches.sort(key=lambda pair: pair[0], reverse=True)
            dedup_queries.append({
                "item_slug": item.slug,
                "name": item.name,
                "type": item.page_type,
                "aliases": item.aliases,
                "candidates": [
                    {
                        "slug": p.slug,
                        "name": p.title,
                        "aliases": p.aliases or [],
                    }
                    for _, p in matches[:5]
                ],
            })

    if not dedup_queries:
        return candidates

    raw = await invoke_fn(
        DEDUP_PROMPT.format(candidates_json=json.dumps(dedup_queries, ensure_ascii=False))
    )
    parsed = _parse_json_object(raw)
    allowed_targets = {
        q["item_slug"]: {c["slug"] for c in q["candidates"]} for q in dedup_queries
    }
    merge_map: dict[str, str] = {}
    for entry in parsed.get("merges", []):
        if not isinstance(entry, dict):
            continue
        src_slug = str(entry.get("source_slug", "")).strip()
        dst_slug = str(entry.get("target_slug", "")).strip()
        if src_slug in allowed_targets and dst_slug in allowed_targets[src_slug]:
            if dst_slug in slug_map:
                merge_map[src_slug] = dst_slug

    merged_by_slug: dict[str, _CandidateItem] = {}
    for item in candidates:
        final_slug = merge_map.get(item.slug, item.slug)
        if final_slug in merged_by_slug:
            target = merged_by_slug[final_slug]
            target.aliases = list(dict.fromkeys([*target.aliases, *item.aliases, item.name]))
            target.cited_chunk_ids = list(
                dict.fromkeys([*target.cited_chunk_ids, *item.cited_chunk_ids])
            )
        else:
            item.slug = final_slug
            merged_by_slug[final_slug] = item
    return list(merged_by_slug.values())


def _chunk_batches(chunks: list[KnowledgeChunk], max_chars: int) -> list[list[KnowledgeChunk]]:
    batches: list[list[KnowledgeChunk]] = []
    current: list[KnowledgeChunk] = []
    chars = 0
    for chunk in chunks:
        c_len = len(chunk.content)
        if current and chars + c_len > max_chars:
            batches.append(current)
            current = []
            chars = 0
        current.append(chunk)
        chars += c_len
    if current:
        batches.append(current)
    return batches


async def ingest_kb_wiki_two_pass(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], Awaitable[str]],
    source_ids: list[str] | None = None,
    granularity: str = "standard",
    language: str = "zh-CN",
) -> WikiTwoPassSummary:
    """Two-pass chunk-cited Wiki builder modeled after WeKnora wiki_ingest_batch.go."""
    gran = granularity if granularity in GRANULARITY_GUIDANCE else "standard"
    stmt = select(KnowledgeSource).where(
        KnowledgeSource.knowledge_base_id == knowledge_base_id,
        KnowledgeSource.status == "ready",
    )
    if source_ids:
        stmt = stmt.where(KnowledgeSource.id.in_(source_ids))
    sources = list(session.scalars(stmt.order_by(KnowledgeSource.id)).all())
    if not sources:
        return WikiTwoPassSummary(0, 0, 0, 0, 0, 0)

    existing_pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    previous_slugs = "\n".join(
        f"- {p.slug}: {p.title}"
        for p in existing_pages
        if p.page_type in {"entity", "concept"}
    ) or "(none)"

    # Maps slug -> list of (source, _CandidateItem, resolved_chunk_ids)
    slug_contributions: dict[str, list[tuple[KnowledgeSource, _CandidateItem, list[str]]]] = (
        defaultdict(list)
    )
    doc_summary_texts: dict[str, str] = {}
    summary_created_or_updated = 0
    chunk_text_by_id: dict[str, str] = {}
    chunk_doc_by_id: dict[str, str] = {}

    for src in sources:
        chunks = list(
            session.scalars(
                select(KnowledgeChunk)
                .where(
                    KnowledgeChunk.source_id == src.id,
                )
                .order_by(KnowledgeChunk.sequence)
            ).all()
        )
        leaf_chunks = [c for c in chunks if c.chunk_role != "parent" and c.content.strip()]
        if not leaf_chunks:
            continue
        for c in leaf_chunks:
            chunk_text_by_id[c.id] = c.content
            chunk_doc_by_id[c.id] = src.id

        # Pass 0: candidate slugs using bounded document digest.
        digest_parts: list[str] = []
        used_chars = 0
        for c in leaf_chunks:
            if used_chars + len(c.content) > 10000:
                break
            digest_parts.append(c.content)
            used_chars += len(c.content)
        pass0_raw = await invoke_fn(
            CANDIDATE_SLUG_PROMPT.format(
                content="\n\n".join(digest_parts),
                previous_slugs=previous_slugs,
                language=language,
                granularity=gran,
                granularity_guidance=GRANULARITY_GUIDANCE[gran],
            )
        )
        pass0 = _parse_json_object(pass0_raw)
        candidates: list[_CandidateItem] = []
        seen_slugs: set[str] = set()
        for ptype, key in (("entity", "entities"), ("concept", "concepts")):
            for item in pass0.get(key, []) or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                slug = _normalize_slug(str(item.get("slug", "")), name, ptype)
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                aliases = [
                    str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()
                ]
                candidates.append(
                    _CandidateItem(
                        page_type=ptype,
                        name=name[:512],
                        slug=slug,
                        aliases=aliases,
                        description=str(item.get("description", "")).strip()[:500],
                        details=str(item.get("details", "")).strip()[:1000],
                    )
                )

        candidates = await _dedup_candidates(
            session,
            knowledge_base_id=knowledge_base_id,
            candidates=candidates,
            invoke_fn=invoke_fn,
        )
        by_slug = {c.slug: c for c in candidates}

        # Pass 1..N: batched [c000] chunk citation extraction (scales beyond single prompt limit).
        for batch in _chunk_batches(leaf_chunks, _MAX_CHUNK_BATCH_CHARS):
            if not by_slug:
                break
            handle_to_chunk: dict[str, str] = {}
            xml_lines: list[str] = []
            for idx, chunk in enumerate(batch):
                handle = f"c{idx:03d}"
                handle_to_chunk[handle] = chunk.id
                xml_lines.append(
                    f'<c id="{handle}">{xml_escape(chunk.content)}</c>'
                )
            candidate_desc = "\n".join(
                f"- {c.slug} ({c.name}, type={c.page_type}): {c.description}"
                for c in by_slug.values()
            )
            cite_raw = await invoke_fn(
                CHUNK_CITATION_PROMPT.format(
                    candidate_slugs=candidate_desc,
                    chunks_xml="\n".join(xml_lines),
                    language=language,
                )
            )
            cite_obj = _parse_json_object(cite_raw)
            citations = cite_obj.get("citations") or {}
            if isinstance(citations, dict):
                for slug, handles in citations.items():
                    if slug not in by_slug or not isinstance(handles, list):
                        continue
                    for h in handles:
                        cid = handle_to_chunk.get(str(h).strip())
                        if cid and cid not in by_slug[slug].cited_chunk_ids:
                            by_slug[slug].cited_chunk_ids.append(cid)
            for new_item in cite_obj.get("new_slugs") or []:
                if not isinstance(new_item, dict):
                    continue
                ptype = str(new_item.get("type", "concept")).strip()
                if ptype not in {"entity", "concept"}:
                    ptype = "concept"
                name = str(new_item.get("name", "")).strip()
                if not name:
                    continue
                slug = _normalize_slug(str(new_item.get("slug", "")), name, ptype)
                resolved_cids = [
                    handle_to_chunk[str(h).strip()]
                    for h in (new_item.get("source_chunks") or [])
                    if str(h).strip() in handle_to_chunk
                ]
                if not resolved_cids:
                    continue
                target = by_slug.get(slug)
                if target is None:
                    target = _CandidateItem(
                        page_type=ptype,
                        name=name[:512],
                        slug=slug,
                        aliases=[
                            str(a).strip()
                            for a in (new_item.get("aliases") or [])
                            if str(a).strip()
                        ],
                        description=str(new_item.get("description", "")).strip()[:500],
                        details=str(new_item.get("details", "")).strip()[:1000],
                    )
                    by_slug[slug] = target
                for cid in resolved_cids:
                    if cid not in target.cited_chunk_ids:
                        target.cited_chunk_ids.append(cid)

        # Fallback: if citations pass didn't attach chunks, keep first chunk provenance for Pass 0.
        for item in by_slug.values():
            cids = item.cited_chunk_ids or [leaf_chunks[0].id]
            slug_contributions[item.slug].append((src, item, cids))

        # Generate document summary page.
        slug_list_text = "\n".join(
            f"[[{c.slug}]] = {c.name}"
            + (f" (Aliases: {', '.join(c.aliases)})" if c.aliases else "")
            for c in by_slug.values()
        ) or "(none)"
        sum_raw = await invoke_fn(
            SUMMARY_PROMPT.format(
                content="\n\n".join(digest_parts),
                extracted_slugs=slug_list_text,
                language=language,
            )
        )
        sum_line, sum_body = _split_summary_line(_strip_inline_chunk_handles(sum_raw))
        if sum_body:
            sum_slug = f"summary/{src.id}"
            doc_summary_texts[src.id] = sum_line or sum_body[:300]
            first_ref = [{"chunk_id": leaf_chunks[0].id, "document_id": src.id}]
            existing_sum = session.scalar(
                select(WikiPage).where(
                    WikiPage.knowledge_base_id == knowledge_base_id,
                    WikiPage.slug == sum_slug,
                )
            )
            if existing_sum is None:
                session.add(
                    WikiPage(
                        knowledge_base_id=knowledge_base_id,
                        slug=sum_slug,
                        title=f"{src.filename} - Summary",
                        page_type="summary",
                        summary=sum_line,
                        content=sum_body,
                        version=1,
                        evidence_refs=first_ref,
                        source_refs=[src.id],
                        chunk_refs=[leaf_chunks[0].id],
                        status="draft",
                        human_edited=False,
                        last_edit_source="pipeline",
                    )
                )
            else:
                edit_page(
                    session,
                    page_id=existing_sum.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=existing_sum.version,
                    title=f"{src.filename} - Summary",
                    summary=sum_line,
                    content=sum_body,
                    evidence_refs=first_ref,
                    source_refs=[src.id],
                    chunk_refs=[leaf_chunks[0].id],
                    is_human=False,
                    allow_shrink=True,
                )
            summary_created_or_updated += 1

    session.flush()

    # Taxonomy Planning across extracted entity/concept slugs.
    planned_folder_by_slug: dict[str, WikiFolder] = {}
    if slug_contributions:
        existing_folders = list(
            session.scalars(
                select(WikiFolder).where(WikiFolder.knowledge_base_id == knowledge_base_id)
            ).all()
        )
        existing_tree = "\n".join(f"- {f.slug}" for f in existing_folders) or "(none)"
        tax_lines: list[str] = []
        for slug, contribs in slug_contributions.items():
            _, item, _ = contribs[0]
            tax_lines.append(
                f"- slug: {slug} | title: {item.name} | type: {item.page_type} "
                f"| about: {item.description[:120]}"
            )
        tax_raw = await invoke_fn(
            TAXONOMY_PLAN_PROMPT.format(
                existing_taxonomy=existing_tree,
                items_block="\n".join(tax_lines),
                language=language,
            )
        )
        tax_obj = _parse_json_object(tax_raw)
        for row in tax_obj.get("assignments") or []:
            if not isinstance(row, dict):
                continue
            slug = str(row.get("slug", "")).strip()
            path = [str(x).strip() for x in (row.get("path") or []) if str(x).strip()]
            if slug in slug_contributions and path:
                folder = ensure_folder_chain(
                    session, knowledge_base_id=knowledge_base_id, path_labels=path
                )
                if folder is not None:
                    planned_folder_by_slug[slug] = folder

    # Prepare handle codec covering all known slugs in KB.
    all_kb_pages = list(
        session.scalars(
            select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
        ).all()
    )
    title_by_slug = {p.slug: p.title for p in all_kb_pages}
    for slug, contribs in slug_contributions.items():
        title_by_slug.setdefault(slug, contribs[0][1].name)

    codec = _SlugHandleCodec(sorted(title_by_slug))

    created_pages = 0
    updated_pages = 0
    deferred_pages = 0
    folders_assigned = 0

    for slug, contribs in slug_contributions.items():
        first_item = contribs[0][1]
        existing = session.scalar(
            select(WikiPage).where(
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.slug == slug,
            )
        )
        existing_body = (
            codec.encode_content(_strip_inline_chunk_handles(existing.content))
            if existing is not None and existing.content.strip()
            else "(New page)"
        )

        # Build verbatim <new_information> from cited chunks up to budget.
        info_blocks: list[str] = []
        used_info = 0
        new_chunk_refs: list[str] = list(existing.chunk_refs or []) if existing else []
        new_source_refs: list[str] = list(existing.source_refs or []) if existing else []
        new_aliases: list[str] = list(existing.aliases or []) if existing else []
        new_ev: list[dict[str, str]] = (
            list(existing.evidence_refs or []) if existing else []
        )
        seen_ev_cids = {
            r.get("chunk_id") for r in new_ev if isinstance(r, dict) and r.get("chunk_id")
        }

        for src, item, cids in contribs:
            if src.id not in new_source_refs:
                new_source_refs.append(src.id)
            for alias in item.aliases:
                if alias not in new_aliases:
                    new_aliases.append(alias)
            chunk_snippets: list[str] = []
            for cid in cids:
                if cid not in new_chunk_refs:
                    new_chunk_refs.append(cid)
                if cid not in seen_ev_cids:
                    seen_ev_cids.add(cid)
                    new_ev.append(
                        {"chunk_id": cid, "document_id": chunk_doc_by_id.get(cid, src.id)}
                    )
                text = chunk_text_by_id.get(cid, "").strip()
                if text and used_info + len(text) <= _MAX_REDUCE_EVIDENCE_CHARS:
                    chunk_snippets.append(text)
                    used_info += len(text)
            body_snippet = "\n\n".join(chunk_snippets) if chunk_snippets else item.details
            doc_ctx = doc_summary_texts.get(src.id, "")
            info_blocks.append(
                f"<document>\n<title>{src.filename}</title>\n"
                + (f"<context>{doc_ctx}</context>\n" if doc_ctx else "")
                + f"<content>\n{body_snippet}\n</content>\n</document>"
            )

        valid_links_lines = [
            f"- {codec.handle_for(s)} ({title})"
            for s, title in title_by_slug.items()
            if s != slug
        ]
        new_section_xml = (
            "<new_information>\n" + "\n\n".join(info_blocks) + "\n</new_information>"
        )
        modify_raw = await invoke_fn(
            PAGE_MODIFY_PROMPT.format(
                page_title=existing.title if existing else first_item.name,
                page_type=first_item.page_type,
                page_slug=slug,
                existing_content=existing_body,
                new_section=new_section_xml,
                retract_section="",
                available_slugs="\n".join(valid_links_lines) or "(none)",
                language=language,
            )
        )
        decoded = _strip_inline_chunk_handles(codec.decode_content(modify_raw))
        summary_line, page_body = _split_summary_line(decoded)
        if not page_body:
            continue

        folder = planned_folder_by_slug.get(slug)
        cat_path = (
            compute_folder_category_path(
                session, knowledge_base_id=knowledge_base_id, folder_id=folder.id
            )
            if folder is not None
            else []
        )
        if existing is None:
            page = WikiPage(
                knowledge_base_id=knowledge_base_id,
                slug=slug,
                title=first_item.name,
                page_type=first_item.page_type,
                summary=summary_line or first_item.description,
                content=page_body,
                version=1,
                evidence_refs=new_ev,
                source_refs=new_source_refs,
                chunk_refs=new_chunk_refs,
                aliases=new_aliases,
                folder_id=folder.id if folder is not None else None,
                category_path=cat_path,
                wiki_path="/".join([*cat_path, first_item.name]),
                status="draft",
                human_edited=False,
                last_edit_source="pipeline",
            )
            session.add(page)
            created_pages += 1
            if folder is not None:
                folders_assigned += 1
        else:
            if not existing.folder_id and folder is not None:
                existing.folder_id = folder.id
                existing.category_path = cat_path
                existing.wiki_path = "/".join([*cat_path, existing.title])
                folders_assigned += 1
            try:
                edit_page(
                    session,
                    page_id=existing.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=existing.version,
                    title=existing.title,
                    content=page_body,
                    summary=summary_line or existing.summary,
                    evidence_refs=new_ev,
                    source_refs=new_source_refs,
                    chunk_refs=new_chunk_refs,
                    aliases=new_aliases,
                    is_human=False,
                )
                updated_pages += 1
            except WikiShrinkGuardError:
                deferred_pages += 1

    session.flush()
    linkified_pages = _finalize_wiki_kb(session, knowledge_base_id)
    return WikiTwoPassSummary(
        summary_pages=summary_created_or_updated,
        created_pages=created_pages,
        updated_pages=updated_pages,
        deferred_pages=deferred_pages,
        folders_assigned=folders_assigned,
        linkified_pages=linkified_pages,
    )


async def ingest_kb_wiki(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], Awaitable[str]],
    auto_linkify: bool = True,
) -> WikiIngestSummary:
    """Aggregate all ready sources in a KB into WikiPages, protecting human edits & linkifying."""
    sources = list(
        session.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    if not sources:
        return WikiIngestSummary(created_pages=0, updated_pages=0, linkified_pages=0)

    all_evidence = []
    for src in sources:
        all_evidence.extend(
            load_source_evidence(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=src.id,
            )
        )

    drafts = await generate_drafts(
        all_evidence,
        knowledge_base_id=knowledge_base_id,
        generate=invoke_fn,
    )

    created = 0
    updated = 0
    for draft in drafts:
        slug = _slugify(draft.topic.title)
        existing = session.scalar(
            select(WikiPage).where(
                WikiPage.knowledge_base_id == knowledge_base_id,
                WikiPage.slug == slug,
            )
        )
        refs = [
            {"chunk_id": ev.chunk_id, "document_id": ev.document_id}
            for ev in draft.topic.evidence
        ]
        if existing is None:
            session.add(
                WikiPage(
                    knowledge_base_id=knowledge_base_id,
                    slug=slug,
                    title=draft.topic.title,
                    page_type=draft.topic.page_type,
                    content=draft.content,
                    version=1,
                    evidence_refs=refs,
                    status="draft",
                    human_edited=False,
                )
            )
            created += 1
        else:
            if existing.content != draft.content or existing.title != draft.topic.title:
                edit_page(
                    session,
                    page_id=existing.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=existing.version,
                    title=draft.topic.title,
                    content=draft.content,
                    is_human=False,
                )
                updated += 1

    session.flush()

    linkified = 0
    if auto_linkify:
        pages = list(
            session.scalars(
                select(WikiPage).where(WikiPage.knowledge_base_id == knowledge_base_id)
            ).all()
        )
        refs = [LinkRef(slug=p.slug, match_text=p.title) for p in pages]
        for page in pages:
            new_content, changed = linkify_content(
                page.content, refs, self_slug=page.slug
            )
            if changed:
                edit_page(
                    session,
                    page_id=page.id,
                    knowledge_base_id=knowledge_base_id,
                    expected_version=page.version,
                    title=page.title,
                    content=new_content,
                    is_human=False,
                )
                linkified += 1

    session.flush()
    return WikiIngestSummary(
        created_pages=created,
        updated_pages=updated,
        linkified_pages=linkified,
    )
