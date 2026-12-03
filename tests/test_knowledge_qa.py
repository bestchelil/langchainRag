import pytest

from backend.app.services.knowledge_qa import build_knowledge_context
from backend.app.services.knowledge_vector import KnowledgeSearchHit
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource


def hit(chunk_id="c1", content="alpha", sequence=0, score=0.9):
    return KnowledgeSearchHit(
        chunk=KnowledgeChunk(id=chunk_id, source_id="s1", sequence=sequence, content=content),
        source=KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="a.txt"),
        score=score,
    )


def test_context_is_bounded_and_keeps_citations():
    result = build_knowledge_context(
        [hit(content="  abc  "), hit("c2", "defghi", 1)],
        knowledge_base_id="kb1",
        max_chars=5,
    )
    assert [(item.chunk_id, item.content) for item in result] == [("c1", "abc"), ("c2", "de")]
    assert result[0].filename == "a.txt"


def test_empty_hits_do_not_create_context():
    assert build_knowledge_context([], knowledge_base_id="kb1") == []


def test_context_rejects_cross_knowledge_base_hit():
    foreign = hit()
    foreign.source.knowledge_base_id = "kb2"
    with pytest.raises(ValueError, match="another knowledge base"):
        build_knowledge_context([foreign], knowledge_base_id="kb1")


def test_rejects_foreign_hit_even_after_budget_is_exhausted():
    foreign = hit("foreign")
    foreign.source.knowledge_base_id = "kb2"
    with pytest.raises(ValueError, match="another knowledge base"):
        build_knowledge_context([hit(content="abc"), foreign], knowledge_base_id="kb1", max_chars=3)


def test_rejects_mismatched_source():
    invalid = hit()
    invalid.chunk.source_id = "other"
    with pytest.raises(ValueError, match="source mismatch"):
        build_knowledge_context([invalid], knowledge_base_id="kb1")


@pytest.mark.parametrize("value", [0, -1, True, "100"])
def test_invalid_budget_rejected(value):
    with pytest.raises(ValueError, match="max_chars"):
        build_knowledge_context([], knowledge_base_id="kb1", max_chars=value)
