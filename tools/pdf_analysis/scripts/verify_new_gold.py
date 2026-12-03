"""Verify each new-doc gold positive needle matches at least one indexed child chunk."""
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import select

from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory

KINDS = {'text': {'text', 'listitem', 'prose', 'heading'},
         'prose': {'text', 'listitem', 'prose', 'heading'},
         'figure': {'figure', 'image', 'caption'}, 'image': {'figure', 'image', 'caption'}}


def norm(value, *, table=False):
    if table:
        value = value.replace(' | ', ' ')
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).casefold()


gold = json.loads(Path("pdf_analysis/acceptance/new_docs_gold.json").read_text(encoding="utf-8"))
ok = True
with get_session_factory()() as s:
    docs = {d.filename: d.id for d in s.scalars(select(TechnicalDocument).where(
        TechnicalDocument.deleted_at.is_(None), TechnicalDocument.status == DocumentStatus.ready))}
    rows_by_filename = defaultdict(list)
    for child in s.scalars(select(DocumentChunk).where(
            DocumentChunk.document_id.in_(docs.values()), DocumentChunk.chunk_role == ChunkRole.child)):
        rows_by_filename[child.document_id].append(child)
    name_to_id = {d.id: d.filename for d in s.scalars(select(TechnicalDocument).where(
        TechnicalDocument.deleted_at.is_(None), TechnicalDocument.status == DocumentStatus.ready))}

for i, q in enumerate(gold, 1):
    if not q["evidence"]:
        continue
    for e in q["evidence"]:
        needle = norm(e["needle"])
        kind = e.get("kind")
        doc_id = docs.get(e["filename"])
        if doc_id is None:
            print(f"[{i}] MISSING DOC {e['filename']}")
            ok = False
            continue
        hits = []
        for c in rows_by_filename[doc_id]:
            pages = (c.source_metadata or {}).get("pages") or [c.page]
            if e["page"] in pages and (not kind or c.block_type in KINDS.get(kind, {kind})):
                if needle and needle in norm(c.content, table=c.block_type == "table"):
                    hits.append((c.block_type, c.page, (c.source_metadata or {}).get("pages")))
        status = "OK" if hits else "NO-MATCH"
        if not hits:
            ok = False
        print(f"[{i}] {status} {e['filename'][:30]} p{e['page']} kind={kind} hits={len(hits)}"
              + (f" {hits[0]}" if hits else f"  needle={e['needle']}"))
print("RESULT:", "ALL MATCH" if ok else "SOME MISSED")
