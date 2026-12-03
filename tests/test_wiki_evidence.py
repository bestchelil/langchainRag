import pytest

from backend.app.services.wiki_evidence import WikiCandidate, WikiEvidence, ground_candidates


def evidence(chunk="c1", kb="kb1", content="source"):
    return WikiEvidence(chunk, "doc1", kb, content)


def test_merges_exact_normalized_topic_with_evidence_union():
    result = ground_candidates([
        WikiCandidate(" RAG ", "concept", ("c1", "c1")),
        WikiCandidate("rag", "entity", ("c2",), ("检索增强生成",)),
    ], [evidence(), evidence("c2")], knowledge_base_id="kb1")
    assert len(result) == 1
    assert result[0].page_type == "concept"
    assert [item.chunk_id for item in result[0].evidence] == ["c1", "c2"]
    assert "检索增强生成" in result[0].aliases


@pytest.mark.parametrize("candidates,items", [
    ([WikiCandidate("RAG", "concept", ("invented",))], [evidence()]),
    ([WikiCandidate("RAG", "concept", ())], [evidence()]),
    ([WikiCandidate("RAG", "concept", ("c1",))], [evidence(kb="foreign")]),
    ([WikiCandidate("RAG", "concept", ("c1",))], [evidence(content=" ")]),
    ([WikiCandidate("", "concept", ("c1",))], [evidence()]),
    ([WikiCandidate("RAG", "unsupported", ("c1",))], [evidence()]),
    ([], [evidence(), evidence(content="different")]),
])
def test_invalid_citations_and_scope_fail_closed(candidates, items):
    with pytest.raises(ValueError):
        ground_candidates(candidates, items, knowledge_base_id="kb1")


def test_no_candidates_returns_no_generated_topics():
    assert ground_candidates([], [evidence()], knowledge_base_id="kb1") == []
