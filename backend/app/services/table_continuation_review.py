"""Detect review-only continuation candidates; never rewrite parsed tables."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ContinuationCandidate:
    previous_line: int
    continuation_line: int
    previous_row: str
    continuation_row: str
    status: str = "needs_review"


def find_continuation_candidates(markdown: str) -> list[ContinuationCandidate]:
    """Flag a blank-leading row after a blank-line table boundary.

    Require equal column counts and a nonempty preceding key. A prose paragraph,
    image, heading or another non-table line resets context. This syntactic rule
    cannot establish that two tables belong together, so no automatic merge.
    Escaped pipes are not handled: such rows are deliberately excluded.
    """
    previous: tuple[int, str, list[str]] | None = None
    boundary = False
    results = []
    for number, line in enumerate(markdown.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            boundary = previous is not None
            continue
        if not stripped.startswith("|") or not stripped.endswith("|") or "\\|" in stripped:
            previous = None
            boundary = False
            continue
        if re.fullmatch(r"[| :\-]+", stripped):
            continue
        cells = [value.strip() for value in stripped[1:-1].split("|")]
        if (boundary and previous is not None and len(cells) == len(previous[2])
                and previous[2][0] and len(cells) >= 3
                and all(not cell for cell in cells[:-1]) and cells[-1]):
            results.append(ContinuationCandidate(previous[0], number, previous[1], line))
        previous = (number, line, cells)
        boundary = False
    return results
