import asyncio

import pytest

from backend.app.services.wiki_evidence import WikiEvidence
from backend.app.services.wiki_generate import generate_drafts


def run(replies, *, budget=24000):
    calls = []

    async def generate(prompt):
        calls.append(prompt)
        return replies.pop(0)

    result = asyncio.run(generate_drafts(
        [WikiEvidence("c1", "d1", "kb1", "RAG combines retrieval and generation.")],
        knowledge_base_id="kb1", generate=generate, max_input_chars=budget,
    ))
    return result, calls


def test_extract_then_generate_grounded_draft():
    drafts, calls = run([
        '[{"title":"RAG","page_type":"concept","chunk_ids":["c1"]}]',
        "# RAG\n检索与生成结合。",
    ])
    assert len(calls) == 2
    assert drafts[0].topic.evidence[0].chunk_id == "c1"
    assert drafts[0].content.startswith("# RAG")


@pytest.mark.parametrize("reply", [
    "not json", "{}", '[{"title":"RAG","page_type":"concept","chunk_ids":["fake"]}]',
    '[{"title":"RAG","page_type":"concept","chunk_ids":"c1"}]',
    '[{"title":"RAG","page_type":"concept","chunk_ids":["c1"],"extra":1}]',
])
def test_invalid_extraction_fails_before_drafting(reply):
    with pytest.raises(ValueError):
        run([reply])


def test_budget_is_rejected_not_truncated():
    with pytest.raises(ValueError, match="budget"):
        run([], budget=1)


def test_empty_draft_is_rejected():
    with pytest.raises(ValueError, match="empty"):
        run(['[{"title":"RAG","page_type":"concept","chunk_ids":["c1"]}]', " "])
