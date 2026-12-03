"""Grounded Wiki draft boundary, independent of model providers and persistence.

This is the first minimal slice of the WeKnora-style candidate -> cited topic
pipeline, not a port of its complete scheduling or update semantics.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class WikiEvidence:
    chunk_id: str
    document_id: str
    knowledge_base_id: str
    content: str


@dataclass(frozen=True)
class WikiCandidate:
    title: str
    page_type: str
    chunk_ids: tuple[str, ...]
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class GroundedTopic:
    title: str
    page_type: str
    aliases: tuple[str, ...]
    evidence: tuple[WikiEvidence, ...]


def ground_candidates(
    candidates: list[WikiCandidate], evidence: list[WikiEvidence], *, knowledge_base_id: str,
) -> list[GroundedTopic]:
    """Validate every citation and merge exact normalized title identities.

    Evidence must already be access-filtered by the caller. KB equality is an
    additional isolation guard, not a substitute for document permissions. No
    semantic/entity resolution is claimed: only case/whitespace normalization.
    Unknown, empty or foreign evidence fails closed instead of silently producing
    a seemingly grounded page. Titles/slugs emitted by a model are not file paths.
    """
    if not knowledge_base_id:
        raise ValueError("knowledge base is required")
    lookup: dict[str, WikiEvidence] = {}
    for item in evidence:
        if (not item.chunk_id or not item.document_id or not item.content.strip()
                or item.knowledge_base_id != knowledge_base_id):
            raise ValueError("invalid or foreign Wiki evidence")
        if item.chunk_id in lookup and lookup[item.chunk_id] != item:
            raise ValueError("conflicting chunk identity")
        lookup[item.chunk_id] = item
    grouped: dict[str, GroundedTopic] = {}
    for candidate in candidates:
        title = " ".join(candidate.title.split())
        if not title or len(title) > 512:
            raise ValueError("invalid Wiki title")
        if candidate.page_type not in {"entity", "concept"}:
            raise ValueError("unsupported candidate page type")
        if not candidate.chunk_ids:
            raise ValueError("Wiki topic requires cited chunks")
        selected = []
        for chunk_id in dict.fromkeys(candidate.chunk_ids):
            if chunk_id not in lookup:
                raise ValueError("unknown Wiki chunk citation")
            selected.append(lookup[chunk_id])
        key = title.casefold()
        previous = grouped.get(key)
        aliases = tuple(dict.fromkeys(
            alias.strip() for alias in candidate.aliases if alias.strip()
        ))
        if previous is not None:
            # Do not create entity/concept twins for the exact same identity.
            # First candidate's type wins until a reviewed taxonomy exists.
            merged = {item.chunk_id: item for item in (*previous.evidence, *selected)}
            selected = list(merged.values())
            aliases = tuple(dict.fromkeys((*previous.aliases, title, *aliases)))
            title, page_type = previous.title, previous.page_type
        else:
            page_type = candidate.page_type
        grouped[key] = GroundedTopic(title, page_type, aliases, tuple(selected))
    return list(grouped.values())
