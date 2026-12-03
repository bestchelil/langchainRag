"""End-to-end KB document ingestion: parse, store images/remap offsets, chunk, VLM captions."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services.chunker import chunk_parent_child
from backend.app.services.ingestion.unified_parser import parse_document_bytes
from backend.app.services.weknora_reader import ParsedDocument, ParsedImage, SourceSpan
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


@dataclass(frozen=True)
class IngestPipelineResult:
    source_id: str
    parent_count: int
    child_count: int
    image_count: int
    status: str


def _safe_asset_name(index: int, image: ParsedImage) -> str:
    raw = Path(image.filename or f"img_{index}.png").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw)
    if not cleaned or cleaned in {".", ".."}:
        cleaned = f"img_{index}.png"
    return f"{index:04d}_{cleaned}"


def rewrite_images_and_remap_spans(
    markdown: str,
    spans: tuple[SourceSpan, ...],
    url_map: dict[str, str],
) -> tuple[str, list[SourceSpan]]:
    """Rewrite markdown image refs to KB asset URLs and shift SourceSpan offsets."""
    if not url_map or not markdown:
        return markdown, list(spans)

    edits: list[tuple[int, int, str]] = []
    for match in _MD_IMAGE_RE.finditer(markdown):
        ref = match.group(2).strip()
        if ref in url_map:
            alt = match.group(1)
            replacement = f"![{alt}]({url_map[ref]})"
            edits.append((match.start(), match.end(), replacement))

    if not edits:
        return markdown, list(spans)

    out_parts: list[str] = []
    cursor = 0
    for start, end, repl in edits:
        out_parts.append(markdown[cursor:start])
        out_parts.append(repl)
        cursor = end
    out_parts.append(markdown[cursor:])
    rewritten = "".join(out_parts)

    def _remap_pos(pos: int) -> int:
        shift = 0
        for start, end, repl in edits:
            orig_len = end - start
            delta = len(repl) - orig_len
            if pos >= end:
                shift += delta
            elif pos > start:
                shift += min(delta, 0)
        return max(0, pos + shift)

    remapped: list[SourceSpan] = []
    for sp in spans:
        new_start = _remap_pos(sp.start)
        new_end = max(new_start, _remap_pos(sp.end))
        remapped.append(
            SourceSpan(start=new_start, end=new_end, locator_json=sp.locator_json)
        )
    return rewritten, remapped


def _page_for_offset(spans: list[SourceSpan], start: int, end: int) -> int | None:
    for sp in spans:
        if sp.end > start and sp.start < end:
            try:
                loc = json.loads(sp.locator_json)
                page = loc.get("page")
                if isinstance(page, int) and page > 0:
                    return page
            except (json.JSONDecodeError, TypeError):
                continue
    return None


def ingest_kb_document(
    session: Session,
    *,
    knowledge_base_id: str,
    filename: str,
    content: bytes,
    settings: Settings,
    asset_root: Path,
    vlm_fn: Callable[[ParsedImage], str] | None = None,
) -> IngestPipelineResult:
    """Parse bytes, persist images & remapped parent/child chunks into KnowledgeSource/Chunk."""
    sha256 = hashlib.sha256(content).hexdigest()
    existing = session.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.source_sha256 == sha256,
        )
    )
    if existing is not None:
        chunks = list(
            session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.source_id == existing.id)
            ).all()
        )
        return IngestPipelineResult(
            source_id=existing.id,
            parent_count=sum(1 for c in chunks if c.chunk_role == "parent"),
            child_count=sum(1 for c in chunks if c.chunk_role != "parent"),
            image_count=0,
            status=existing.status,
        )

    parsed: ParsedDocument = parse_document_bytes(content, filename=filename, settings=settings)

    src = KnowledgeSource(
        knowledge_base_id=knowledge_base_id,
        filename=filename,
        source_sha256=sha256,
        artifact_path=f"kb:{knowledge_base_id}/{sha256}",
        source_type="upload",
        status="processing",
    )
    session.add(src)
    session.flush()

    url_map: dict[str, str] = {}
    stored_images: list[tuple[ParsedImage, str]] = []
    if parsed.images:
        img_dir = (asset_root / knowledge_base_id / src.id).resolve()
        img_dir.mkdir(parents=True, exist_ok=True)
        for idx, img in enumerate(parsed.images):
            safe_name = _safe_asset_name(idx, img)
            (img_dir / safe_name).write_bytes(img.data)
            public_url = f"/api/knowledge-bases/{knowledge_base_id}/assets/{src.id}/{safe_name}"
            if img.original_ref:
                url_map[img.original_ref] = public_url
            stored_images.append((img, public_url))

    markdown, remapped_spans = rewrite_images_and_remap_spans(
        parsed.markdown, parsed.sources, url_map
    )

    parents = chunk_parent_child(
        markdown,
        parent_size=settings.parent_chunk_size,
        parent_overlap=settings.parent_chunk_overlap,
        child_size=settings.child_chunk_size,
        child_overlap=settings.child_chunk_overlap,
    )

    seq = 0
    parent_count = 0
    child_count = 0
    cursor = 0

    for p in parents:
        p_start = markdown.find(p.content, cursor)
        if p_start < 0:
            p_start = cursor
        p_end = p_start + len(p.content)
        cursor = p_end
        p_page = _page_for_offset(remapped_spans, p_start, p_end)
        p_row = KnowledgeChunk(
            source_id=src.id,
            sequence=seq,
            start_offset=p_start,
            end_offset=p_end,
            content=p.content,
            locators=[{"page": p_page}] if p_page else [],
            chunk_role="parent",
            parent_id=None,
            block_type="text",
            page=p_page,
        )
        session.add(p_row)
        session.flush()
        seq += 1
        parent_count += 1

        c_cursor = p_start
        for child in p.children:
            child_text = child.content
            c_start = markdown.find(child_text, c_cursor)
            if c_start < 0:
                c_start = p_start
            c_end = c_start + len(child_text)
            c_cursor = c_end
            c_page = _page_for_offset(remapped_spans, c_start, c_end) or p_page
            session.add(
                KnowledgeChunk(
                    source_id=src.id,
                    sequence=seq,
                    start_offset=c_start,
                    end_offset=c_end,
                    content=child_text,
                    locators=[{"page": c_page}] if c_page else [],
                    chunk_role="child",
                    parent_id=p_row.id,
                    block_type="text",
                    page=c_page,
                )
            )
            seq += 1
            child_count += 1

    if vlm_fn is not None and stored_images:
        for img, public_url in stored_images:
            caption = vlm_fn(img).strip()
            if caption:
                session.add(
                    KnowledgeChunk(
                        source_id=src.id,
                        sequence=seq,
                        start_offset=0,
                        end_offset=len(caption),
                        content=f"[图片描述 {public_url}]\n{caption}",
                        locators=[],
                        chunk_role="child",
                        parent_id=None,
                        block_type="image",
                        page=None,
                    )
                )
                seq += 1
                child_count += 1

    src.status = "ready"
    session.flush()
    return IngestPipelineResult(
        source_id=src.id,
        parent_count=parent_count,
        child_count=child_count,
        image_count=len(stored_images),
        status=src.status,
    )
