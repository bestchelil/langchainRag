"""Conservative table row/page candidates, not verified cell-level alignment."""

import json
import re
from dataclasses import dataclass

from backend.app.services.weknora_reader import SourceSpan


@dataclass(frozen=True)
class RowAlignment:
    row: str
    anchors: tuple[str, ...]
    candidate_pages: tuple[int, ...]
    status: str


def align_table_rows(markdown: str, raw: str, spans: tuple[SourceSpan, ...]) -> list[RowAlignment]:
    """Require >=2 distinct identifiers on one source page to suggest a match.

    Matching identifiers within a page does not prove row or cell equivalence.
    Only returns page candidates; never copies bounding boxes from unrelated spans.
    Cross-page continuation rows without identifiers remain unresolved.
    """
    page_text: dict[int, list[str]] = {}
    for span in spans:
        if not 0 <= span.start < span.end <= len(raw):
            raise ValueError("invalid source span")
        locator = json.loads(span.locator_json)
        page = locator.get("page")
        if locator.get("type") == "pdf" and type(page) is int and page > 0:
            page_text.setdefault(page, []).append(raw[span.start:span.end])
    pages = {page: "\n".join(text) for page, text in page_text.items()}
    results = []
    for line in markdown.splitlines():
        if not line.startswith("|") or not line.endswith("|"):
            continue
        if re.fullmatch(r"[| :\-]+", line):
            continue
        anchors = tuple(dict.fromkeys(re.findall(
            r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+"
            r"|(?<![A-Za-z0-9_])IO\d+(?![A-Za-z0-9_])", line,
        )))
        candidates = []
        if len(anchors) >= 2:
            for page, text in pages.items():
                if all(re.search(r"(?<![A-Za-z0-9_])" + re.escape(anchor)
                                 + r"(?![A-Za-z0-9_])", text) for anchor in anchors):
                    candidates.append(page)
        status = "candidate" if len(candidates) == 1 else (
            "ambiguous" if candidates else "unresolved"
        )
        results.append(RowAlignment(line, anchors, tuple(sorted(candidates)), status))
    return results
