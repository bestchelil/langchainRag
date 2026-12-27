"""围绕 IsolatedMilvusBackend、切分器、重试、日志与图谱重建的聚焦单元测试。"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from backend.app.core.retry import CircuitBreaker, llm_retry
from backend.app.logging_config import JsonFormatter, setup_logging
from backend.app.services.chunker import (
    chunk_blocks,
    chunk_parent_child,
    serialize_bbox,
    split_recursive,
    split_semantic,
)
from backend.app.services.graph_rag.extractor import (
    extract_and_store_triples,
    parse_triples_json,
    rebuild_kb_graph,
)
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


def test_isolated_milvus_backend_full_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSchema:
        def __init__(self) -> None:
            self.fields: list[str] = []
            self.functions: list[object] = []

        def add_field(self, name: str, *_args, **_kwargs) -> None:
            self.fields.append(name)

        def add_function(self, fn: object) -> None:
            self.functions.append(fn)

    class _FakeIndexParams:
        def __init__(self) -> None:
            self.indexes: list[str] = []

        def add_index(self, *, field_name: str, **_kwargs) -> None:
            self.indexes.append(field_name)

    class _FakeClient:
        def __init__(self, **_kwargs) -> None:
            self.created = False
            self.upserted: list[dict] = []
            self.flushed = False
            self.deleted_filters: list[str] = []

        def has_collection(self, _name: str) -> bool:
            return self.created

        def create_schema(self, **_kwargs) -> _FakeSchema:
            return _FakeSchema()

        def prepare_index_params(self) -> _FakeIndexParams:
            return _FakeIndexParams()

        def create_collection(self, **_kwargs) -> None:
            self.created = True

        def upsert(self, *, collection_name: str, data: list[dict]) -> None:
            self.upserted.extend(data)

        def flush(self, *, collection_name: str) -> None:
            self.flushed = True

        def search(self, *, anns_field: str, **_kwargs):
            return [
                [
                    {
                        "id": "rec-1",
                        "distance": 0.92,
                        "entity": {
                            "knowledge_base_id": "kb-1",
                            "embedding_model_id": "bge-m3",
                            "source_id": "src-1",
                            "chunk_id": "chk-1",
                            "content": f"hit-{anns_field}",
                        },
                    }
                ]
            ]

        def delete(self, *, collection_name: str, filter: str = "", **_kwargs) -> None:
            self.deleted_filters.append(filter)

    fake_client = _FakeClient()
    monkeypatch.setattr(
        "backend.app.services.isolated_milvus.MilvusClient", lambda **_kw: fake_client
    )

    with pytest.raises(ValueError):
        IsolatedMilvusBackend(uri="", collection_name="c", dimension=4)
    with pytest.raises(ValueError):
        IsolatedMilvusBackend(uri="http://m", collection_name="", dimension=4)
    with pytest.raises(ValueError):
        IsolatedMilvusBackend(uri="http://m", collection_name="c", dimension=0)

    backend = IsolatedMilvusBackend(uri="http://m:19530", collection_name="iso_col", dimension=4)
    with pytest.raises(IsolatedMilvusError):
        backend.search(vector=[0.1, 0.2, 0.3, 0.4], top_k=5, filters={
            "knowledge_base_id": "kb-1",
            "embedding_model_id": "bge-m3",
        })

    backend.ensure_collection()
    assert fake_client.created is True
    backend.ensure_collection()  # 幂等

    with pytest.raises(IsolatedMilvusError):
        backend.upsert(records=[{"id": "1", "vector": [1.0, 2.0]}])
    with pytest.raises(IsolatedMilvusError):
        backend.upsert(records=[{"id": "1", "vector": [1.0, float("nan"), 0.0, 0.0]}])

    backend.upsert(
        records=[
            {
                "id": "rec-1",
                "knowledge_base_id": "kb-1",
                "embedding_model_id": "bge-m3",
                "generation": 2,
                "source_id": "src-1",
                "chunk_id": "chk-1",
                "content": "向量测试文本",
                "vector": [0.1, 0.2, 0.3, 0.4],
            }
        ]
    )
    assert fake_client.flushed is True
    assert len(fake_client.upserted) == 1

    dense = backend.search(
        vector=[0.1, 0.2, 0.3, 0.4],
        top_k=3,
        filters={"knowledge_base_id": "kb-1", "embedding_model_id": "bge-m3", "generation": 2},
    )
    assert dense[0]["content"] == "hit-vector"

    assert backend.sparse_search(query_tokens="   ", top_k=3, filters={}) == []
    sparse = backend.sparse_search(
        query_tokens="向量 测试",
        top_k=3,
        filters={"knowledge_base_id": "kb-1", "embedding_model_id": "bge-m3", "generation": 2},
    )
    assert sparse[0]["content"] == "hit-sparse"

    with pytest.raises(IsolatedMilvusError):
        backend.search(vector=[0.1, 0.2, 0.3, 0.4], top_k=200, filters={
            "knowledge_base_id": "kb-1", "embedding_model_id": "bge-m3"
        })
    with pytest.raises(IsolatedMilvusError):
        backend.search(vector=[0.1, 0.2, 0.3, 0.4], top_k=5, filters={
            "knowledge_base_id": "kb-1", "embedding_model_id": "bge-m3", "generation": 0
        })

    backend.delete_source_vectors(knowledge_base_id="kb-1", source_id="src-1")
    backend.delete_stale_generations(knowledge_base_id="kb-1", keep_generation=2)
    assert len(fake_client.deleted_filters) == 2


def test_chunker_recursive_semantic_and_blocks() -> None:
    text = "第一段很长的内容，包含多个句子。第二句话在这里继续说明。\n\n第三段包含技术细节！"
    chunks = split_recursive(text, chunk_size=22, overlap=4)
    assert len(chunks) >= 2
    assert all(c.token_count > 0 for c in chunks)

    pc = chunk_parent_child(text, parent_size=40, parent_overlap=0, child_size=20, child_overlap=4)
    assert len(pc) >= 1
    assert sum(len(p.children) for p in pc) >= len(pc)

    def _embed(sents: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if i == 0 else [0.0, 1.0] for i, _ in enumerate(sents)]

    sem = split_semantic(
        "第一句技术概述非常关键，需要凑够最小长度。" * 4 + "第二句完全转向另外的主题！",
        embed=_embed,
        threshold=0.5,
        min_chunk_chars=20,
    )
    assert len(sem) == 2

    blocks = [
        SimpleNamespace(
            page=1,
            bbox=(1.0, 2.0, 3.0, 4.0),
            block_type="text",
            text="正文内容。",
            anchor_id="a1",
        ),
        SimpleNamespace(page=1, bbox=None, block_type="text", text="   ", anchor_id=None),
        SimpleNamespace(
            page=2,
            bbox=(0.0, 0.0, 10.0, 10.0),
            block_type="image",
            text="",
            anchor_id="img1",
        ),
        SimpleNamespace(
            page=2,
            bbox=None,
            block_type="code",
            text="def f():\n    return 1\n\ndef g():\n    return 2",
            anchor_id="c1",
        ),
        SimpleNamespace(
            page=3,
            bbox=None,
            block_type="table",
            text="| a | b |\n| 1 | 2 |",
            anchor_id="t1",
        ),
    ]
    bchunks = chunk_blocks(blocks, parent_size=100, child_size=25, child_overlap=5)
    assert [b.block_type for b in bchunks] == ["text", "image", "code", "table"]
    assert serialize_bbox((1.234, 2.5, 3.0, 4.0)) == "1.23,2.50,3.00,4.00"
    assert serialize_bbox(None) is None


def test_retry_circuit_breaker_and_json_logging() -> None:
    calls = 0

    @llm_retry()
    def _flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise TimeoutError("transient")
        return "ok"

    assert _flaky() == "ok"
    assert calls == 2

    breaker = CircuitBreaker(failure_threshold=2, cooldown=60.0)

    @breaker
    def _fail() -> None:
        raise ValueError("bad")

    with pytest.raises(ValueError):
        _fail()
    with pytest.raises(ValueError):
        _fail()
    assert breaker.is_open is True
    with pytest.raises(ConnectionError, match="熔断器打开"):
        _fail()
    breaker.record_success()
    assert breaker.is_open is False

    setup_logging(level=logging.INFO)
    fmt = JsonFormatter()
    rec = logging.LogRecord("test.logger", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    rec.extra_id = "req-1"
    formatted = fmt.format(rec)
    assert '"msg": "hello world"' in formatted
    assert '"extra_id": "req-1"' in formatted


def test_graph_triples_compat_and_rebuild_kb_graph(db_session: Session) -> None:
    kb = KnowledgeBase(name="重建图谱测试", created_by="u1")
    db_session.add(kb)
    db_session.flush()

    src_ok = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="ok.txt",
        source_sha256="1" * 64,
        artifact_path="kb:1",
        status="ready",
    )
    src_err = KnowledgeSource(
        knowledge_base_id=kb.id,
        filename="err.txt",
        source_sha256="2" * 64,
        artifact_path="kb:2",
        status="ready",
    )
    db_session.add_all([src_ok, src_err])
    db_session.flush()

    c_ok = KnowledgeChunk(
        source_id=src_ok.id,
        sequence=0,
        start_offset=0,
        end_offset=20,
        content="FastAPI 依赖 Starlette",
        chunk_role="child",
    )
    c_err = KnowledgeChunk(
        source_id=src_err.id,
        sequence=0,
        start_offset=0,
        end_offset=20,
        content="触发异常",
        chunk_role="child",
    )
    db_session.add_all([c_ok, c_err])
    db_session.flush()

    triples_json = (
        '```json\n[{"subject": "FastAPI", "predicate": "基于", "object": "Starlette"}]\n```'
    )
    triples = extract_and_store_triples(
        db_session,
        knowledge_base_id=kb.id,
        chunk_id=c_ok.id,
        content=c_ok.content,
        invoke_fn=lambda _p: triples_json,
        source_id=src_ok.id,
    )
    assert len(triples) == 1
    assert parse_triples_json('[{"subject":"A","predicate":"p","object":"B"}]')[0].subject == "A"

    def _rebuild_invoke(prompt: str) -> str:
        if "触发异常" in prompt:
            raise RuntimeError("llm down")
        if "EntityTypes" in prompt:
            return (
                '[{"title": "FastAPI", "type": "Product", "description": "Web"}, '
                '{"title": "Starlette", "type": "Product", "description": "ASGI"}]'
            )
        return (
            '[{"source": "FastAPI", "target": "Starlette", "description": "基于", "strength": 9}]'
        )

    totals = rebuild_kb_graph(
        db_session,
        knowledge_base_id=kb.id,
        invoke_fn=_rebuild_invoke,
        extraction_mode="two_stage",
    )
    assert totals["sources_processed"] == 1
    assert totals["entities"] == 2
    assert totals["relations"] == 1
    db_session.refresh(src_ok)
    db_session.refresh(src_err)
    assert src_ok.graph_status == "ready"
    assert src_err.graph_status == "failed"
