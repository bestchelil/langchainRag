"""Relation expansion uses exact vector hits and local SQL only (in-memory SQLite)."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.services import retrieval_service as retrieval
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument


def _meta(atom_id, *relations, **extra):
    return {
        "rule_version": "structured-v2", "atom_id": atom_id, "relations": list(relations),
        **extra,
    }


def _edge(src, dst, kind="number_ref_to"):
    return {"source_id": src, "target_id": dst, "kind": kind, "evidence": "explicit label"}


def _doc(session, doc_id, status=DocumentStatus.ready):
    session.add(TechnicalDocument(
        id=doc_id, filename=f"{doc_id}.pdf", stored_path=f"/{doc_id}.pdf",
        content_type="application/pdf", content_hash=doc_id, status=status,
    ))


def _parent(session, doc_id, seq, content, *atoms, v2=True):
    session.add(DocumentChunk(
        id=f"{doc_id}-p{seq}", document_id=doc_id, seq=seq, content=content,
        chunk_role=ChunkRole.parent,
        source_metadata={"rule_version": "structured-v2", "atom_ids": list(atoms)} if v2 else None,
    ))


def _child(session, doc_id, seq, parent_seq, content, atom_id, *, meta, kind="text", page=1):
    child_id = f"{doc_id}-c{seq}"
    session.add(DocumentChunk(
        id=child_id, document_id=doc_id, seq=seq, content=content, atom_id=atom_id,
        chunk_role=ChunkRole.child, parent_id=f"{doc_id}-p{parent_seq}",
        source_metadata=meta, block_type=kind, page=page,
    ))
    return {
        "id": child_id, "document_id": doc_id, "seq": seq, "parent_seq": parent_seq,
        "parent_id": f"{doc_id}-p{parent_seq}", "content": content, "score": 0.9,
    }


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    TechnicalDocument.__table__.create(engine)
    DocumentChunk.__table__.create(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def _stub_recall(monkeypatch, hits):
    embed = Mock(return_value=[0.1])
    dense = Mock(return_value=hits)
    sparse = Mock(return_value=[])
    monkeypatch.setattr(
        retrieval.embedding_factory, "create_embedding", Mock(return_value=SimpleNamespace(
            embed_query=embed,
        )),
    )
    monkeypatch.setattr(retrieval, "dense_search", dense)
    monkeypatch.setattr(retrieval, "sparse_search", sparse)
    return embed, dense, sparse


def _settings(**kwargs):
    return Settings(_env_file=None, deepseek_api_key="test", database_url="sqlite://",
                    jwt_secret_key="test", **kwargs)


def test_default_related_context_is_reverse_exact_doc_scoped_and_one_hop(session, monkeypatch):
    edge = _edge("target", "hit")  # Traversal from the target end is permitted.
    _doc(session, "doc")
    _doc(session, "other")
    _parent(session, "doc", 0, "Primary content", "hit", "untouched")
    _parent(session, "doc", 1, "Related content", "target", "hidden-neighbor")
    _parent(session, "doc", 2, "One hop only", "second-hop", "nonhit-edge")
    _parent(session, "other", 0, "Wrong document", "target", "other-only")
    hit = _child(session, "doc", 0, 0, "Primary content", "hit", meta=_meta(
        "hit", edge, _edge("other-only", "hit"), _edge("unrelated", "nonhit-edge"),
    ))
    wrong_hit = {**hit, "id": "stale-id", "score": 1.0}
    # Metadata from the vector hit isn't trusted; the exact SQL row is authoritative.
    hit["source_metadata"] = _meta("wrong", _edge("wrong", "nonhit-edge"))
    _child(session, "doc", 1, 0, "Never hit", "untouched", meta=_meta(
        "untouched", _edge("untouched", "nonhit-edge"),
    ))
    _child(session, "doc", 2, 1, "Title only", "target", meta=_meta("target"), kind="heading")
    _child(session, "doc", 3, 1, "Related data", "target", meta=_meta(
        "target", edge, _edge("target", "second-hop"),
    ), kind="table", page=7)
    _child(session, "doc", 4, 2, "No second hop", "second-hop", meta=_meta("second-hop"))
    _child(session, "doc", 5, 2, "No unrelated", "nonhit-edge", meta=_meta("nonhit-edge"))
    _child(session, "other", 0, 0, "Cross-doc wrong", "target", meta=_meta("target"))
    _child(session, "other", 1, 0, "Cross-doc wrong", "other-only", meta=_meta("other-only"))
    session.flush()
    calls = _stub_recall(monkeypatch, [wrong_hit, hit])
    sql = []
    event.listen(session.get_bind(), "before_cursor_execute", lambda *args: sql.append(args[2]))

    result = retrieval.hybrid_retrieve(session, "query", top_k=1, settings=_settings())

    assert [source["id"] for source in result.sources] == ["doc-c0"]
    assert [b.content for b in result.context_blocks] == ["Primary content", "Related data"]
    related = result.context_blocks[1]
    assert related.hit_child_seqs == []
    assert related.page == 7 and related.block_type == "table"
    assert related.source_metadata["relation_expansion"] == {
        "hit_child_id": "doc-c0", "hit_child_seq": 0, "hit_atom_id": "hit",
        "related_child_id": "doc-c3", "related_child_seq": 3, "edge": edge,
    }
    text = retrieval.build_context_text(result.context_blocks)
    assert text == (
        "【doc.pdf · 父块#1】\nPrimary content\n"
        "【doc.pdf · 父块#2 · 第7页】\nRelated data"
    )
    assert result.context_chars == len(text)
    assert sum("candidate_rank" in statement for statement in sql) == 1
    assert [call.call_count for call in calls] == [1, 1, 1]


@pytest.mark.parametrize("opt_out", [True, False])
def test_primary_budget_and_legacy_never_trigger_expansion(session, monkeypatch, opt_out):
    _doc(session, "doc")
    _parent(session, "doc", 0, "Primary", "hit", v2=opt_out)
    _parent(session, "doc", 1, "Related", "target")
    hit = _child(session, "doc", 0, 0, "Primary", "hit", meta=(
        _meta("hit", _edge("hit", "target")) if opt_out else {"relations": [_edge("hit", "target")]}
    ))
    _child(session, "doc", 1, 1, "Related", "target", meta=_meta("target"))
    session.flush()
    _stub_recall(monkeypatch, [hit])
    lookup = Mock(side_effect=AssertionError("unexpected relation lookup"))
    monkeypatch.setattr(retrieval, "_related_views", lookup)

    result = retrieval.hybrid_retrieve(
        session, "query", settings=_settings(retrieval_relation_expansion_enabled=not opt_out),
    )

    assert [b.content for b in result.context_blocks] == ["Primary"]
    lookup.assert_not_called()


def test_fallback_seeds_only_displayed_hit_and_uses_leftover_budget(session, monkeypatch):
    _doc(session, "doc")
    _parent(session, "doc", 0, "Long primary full block " * 30, "long", "short", "same-parent")
    _parent(session, "doc", 1, "Unshown hit target", "unshown-target")
    _parent(session, "doc", 2, "Primary two", "primary-two")
    _parent(session, "doc", 3, "Not enough budget", "late-target")
    hit0 = _child(session, "doc", 0, 0, "Long hit " * 30, "long", meta=_meta(
        "long", _edge("long", "unshown-target"),
    ))
    hit1 = _child(session, "doc", 1, 0, "Short hit", "short", meta=_meta(
        "short", _edge("short", "primary-two"), _edge("short", "same-parent"),
        _edge("short", "late-target"),
    ))
    _child(session, "doc", 2, 0, "Same parent evidence", "same-parent", meta=_meta("same-parent"))
    _child(session, "doc", 3, 1, "Not seeded", "unshown-target", meta=_meta("unshown-target"))
    hit4 = _child(session, "doc", 4, 2, "Primary two", "primary-two", meta=_meta("primary-two"))
    _child(session, "doc", 5, 3, "Related content " * 30, "late-target", meta=_meta("late-target"))
    session.flush()
    _stub_recall(monkeypatch, [hit0, hit1, hit4])

    result = retrieval.hybrid_retrieve(
        session, "query", settings=_settings(retrieval_budget_chars=120),
    )

    assert [b.content for b in result.context_blocks] == [
        "Short hit", "Primary two", "Same parent evidence",
    ]
    assert result.context_blocks[0].hit_child_seqs == [1]
    relation = result.context_blocks[2].source_metadata["relation_expansion"]
    assert relation["hit_child_id"] == "doc-c1"
    assert result.context_chars == len(retrieval.build_context_text(result.context_blocks)) <= 120


def test_primary_cannot_be_displaced_and_zero_remaining_budget_never_queries(session, monkeypatch):
    _doc(session, "doc")
    _parent(session, "doc", 0, "Primary", "hit")
    _parent(session, "doc", 1, "Other primary", "another-hit")
    hit = _child(session, "doc", 0, 0, "Primary", "hit", meta=_meta("hit", _edge("hit", "target")))
    other = _child(session, "doc", 1, 1, "Other primary", "another-hit", meta=_meta("another-hit"))
    session.flush()
    _stub_recall(monkeypatch, [hit, other])
    lookup = Mock(side_effect=AssertionError("unexpected relation lookup"))
    monkeypatch.setattr(retrieval, "_related_views", lookup)
    budget = len("【doc.pdf · 父块#1】\nPrimary\n【doc.pdf · 父块#2】\nOther primary")

    result = retrieval.hybrid_retrieve(
        session, "query", settings=_settings(retrieval_budget_chars=budget),
    )

    assert [b.content for b in result.context_blocks] == ["Primary", "Other primary"]
    assert result.context_chars == budget
    lookup.assert_not_called()


def test_relation_target_and_context_block_counts_are_bounded(session, monkeypatch):
    _doc(session, "doc")
    _parent(session, "doc", 0, "Primary", "hit")
    edges = [_edge("hit", f"layout-{n}", kind="next_to") for n in range(18)]
    edges += [_edge("hit", f"weak-{n}", kind="lead_in_of") for n in range(18)]
    edges += [_edge("hit", f"target-{n}") for n in range(18)]
    hit = _child(session, "doc", 0, 0, "Primary", "hit", meta=_meta("hit", *edges))
    for seq in range(1, 19):
        atom = f"target-{seq - 1}"
        _parent(session, "doc", seq, atom, atom)
        _child(session, "doc", seq, seq, atom, atom, meta=_meta(atom))
    session.flush()
    _stub_recall(monkeypatch, [hit])
    lookup = Mock(wraps=retrieval._related_views)
    monkeypatch.setattr(retrieval, "_related_views", lookup)

    result = retrieval.hybrid_retrieve(session, "query", settings=_settings())

    assert [b.content for b in result.context_blocks] == ["Primary", "target-0", "target-1"]
    lookup.assert_called_once()
    assert lookup.call_args.args[1] == [("doc", f"target-{n}") for n in range(16)]
