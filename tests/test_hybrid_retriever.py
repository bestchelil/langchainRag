"""Phase 3 Step 2 测试：多知识库混合检索、批量 SQL 校验与父块按预算展开。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from backend.app.services.retrieval import (
    EvidenceBundle,
    KnowledgeRetriever,
    RetrievalOptions,
    build_context_text,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from tests.conftest import make_test_settings


class _FakeEmbeddings:
    def __init__(self, dim: int = 4) -> None:
        self.dim = dim
        self.query_calls: list[str] = []

    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str):
        self.query_calls.append(text)
        return [1.0, 0.0, 0.0, 0.0]


class _FakeHybridStore:
    def __init__(self) -> None:
        self.records: list[dict] = []
        self.dense_filters: list[dict] = []
        self.sparse_filters: list[dict] = []

    def ensure_collection(self) -> None:
        return None

    def upsert(self, *, records) -> None:
        self.records.extend(records)

    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None:
        self.records = [
            r
            for r in self.records
            if not (r["knowledge_base_id"] == knowledge_base_id and r["source_id"] == source_id)
        ]

    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None:
        self.records = [
            r
            for r in self.records
            if not (
                r["knowledge_base_id"] == knowledge_base_id
                and r["generation"] != keep_generation
            )
        ]

    def _match(self, rec: dict, filters: dict) -> bool:
        return (
            rec["knowledge_base_id"] == filters["knowledge_base_id"]
            and rec["embedding_model_id"] == filters["embedding_model_id"]
            and rec["generation"] == filters.get("generation")
        )

    def search(self, *, vector, top_k: int, filters):
        self.dense_filters.append(dict(filters))
        matched = [r for r in self.records if self._match(r, filters)]
        matched.sort(key=lambda r: float(r.get("dense_score", 0.5)), reverse=True)
        return [{**r, "score": float(r.get("dense_score", 0.5))} for r in matched[:top_k]]

    def sparse_search(self, *, query_tokens: str, top_k: int, filters):
        self.sparse_filters.append(dict(filters))
        tokens = set(query_tokens.split())
        matched = []
        for rec in self.records:
            if not self._match(rec, filters):
                continue
            overlap = sum(1 for tok in tokens if tok in rec["content"])
            if overlap > 0 or "sparse_score" in rec:
                score = float(rec.get("sparse_score", overlap + 0.1))
                matched.append((score, rec))
        matched.sort(key=lambda pair: pair[0], reverse=True)
        return [{**r, "score": s} for s, r in matched[:top_k]]


def _seed_parent_and_children(
    session: Session,
    *,
    kb_id: str,
    filename: str,
    parent_text: str,
    children_texts: list[str],
    status: str = "ready",
    page: int = 2,
) -> tuple[KnowledgeSource, KnowledgeChunk, list[KnowledgeChunk]]:
    src = KnowledgeSource(
        knowledge_base_id=kb_id,
        filename=filename,
        source_sha256=f"{kb_id}-{filename}"[:64].ljust(64, "0"),
        artifact_path=f"kb:{kb_id}/{filename}",
        status=status,
    )
    session.add(src)
    session.flush()

    parent = KnowledgeChunk(
        source_id=src.id,
        sequence=0,
        start_offset=0,
        end_offset=len(parent_text),
        content=parent_text,
        chunk_role="parent",
        page=page,
        block_type="text",
        locators=[{"page": page}],
    )
    session.add(parent)
    session.flush()

    children: list[KnowledgeChunk] = []
    for idx, text in enumerate(children_texts, start=1):
        c = KnowledgeChunk(
            source_id=src.id,
            sequence=idx,
            start_offset=idx * 10,
            end_offset=idx * 10 + len(text),
            content=text,
            chunk_role="child",
            parent_id=parent.id,
            page=page,
            block_type="text",
            locators=[{"page": page, "context_header": f"[{filename}]"}],
        )
        session.add(c)
        children.append(c)
    session.flush()
    return src, parent, children


def test_multi_kb_hybrid_retrieval_isolation_and_parent_dedup(db_session: Session) -> None:
    kb1 = KnowledgeBase(
        name="硬件手册库",
        created_by="u1",
        embedding_model_id="fake-embed-v1",
        active_generation=2,
    )
    kb2 = KnowledgeBase(
        name="软件架构库",
        created_by="u1",
        embedding_model_id="fake-embed-v1",
        active_generation=1,
    )
    kb_other_model = KnowledgeBase(
        name="异构模型库",
        created_by="u1",
        embedding_model_id="other-model-v9",
        active_generation=1,
    )
    db_session.add_all([kb1, kb2, kb_other_model])
    db_session.flush()

    parent1_text = (
        "【父块1完整说明】ESP32-S3 GPIO48 控制板载 RGB LED，需要注意电源供电和引脚复用规则。"
    )
    src1, p1, ch1 = _seed_parent_and_children(
        db_session,
        kb_id=kb1.id,
        filename="esp32.pdf",
        parent_text=parent1_text,
        children_texts=[
            "ESP32-S3 GPIO48 用于控制 RGB LED 灯珠。",
            "引脚复用规则要求上电时保持 GPIO48 浮空。",
        ],
        page=5,
    )
    src2, p2, ch2 = _seed_parent_and_children(
        db_session,
        kb_id=kb2.id,
        filename="arch.md",
        parent_text="【父块2完整说明】系统采用 HybridGraphRetriever 实现混合检索与图谱融合。",
        children_texts=["HybridGraphRetriever 融合 Dense 与 BM25 召回结果。"],
        page=1,
    )
    db_session.commit()

    store = _FakeHybridStore()
    store.upsert(
        records=[
            # 旧 generation=1 的脏向量（不得命中！）
            {
                "id": "stale-1",
                "knowledge_base_id": kb1.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 1,
                "source_id": src1.id,
                "chunk_id": ch1[0].id,
                "content": ch1[0].content,
                "dense_score": 0.99,
                "sparse_score": 9.9,
            },
            # KB1 当前 generation=2 的两个同父子块
            {
                "id": "kb1-c0",
                "knowledge_base_id": kb1.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 2,
                "source_id": src1.id,
                "chunk_id": ch1[0].id,
                "content": ch1[0].content,
                "dense_score": 0.92,
                "sparse_score": 5.0,
            },
            {
                "id": "kb1-c1",
                "knowledge_base_id": kb1.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 2,
                "source_id": src1.id,
                "chunk_id": ch1[1].id,
                "content": ch1[1].content,
                "dense_score": 0.85,
                "sparse_score": 3.0,
            },
            # KB2 generation=1
            {
                "id": "kb2-c0",
                "knowledge_base_id": kb2.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 1,
                "source_id": src2.id,
                "chunk_id": ch2[0].id,
                "content": ch2[0].content,
                "dense_score": 0.75,
                "sparse_score": 1.0,
            },
        ]
    )

    embeddings = _FakeEmbeddings(dim=4)
    settings = make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4)
    retriever = KnowledgeRetriever(
        session=db_session,
        embeddings=embeddings,
        vector_store=store,
        settings=settings,
    )

    bundle = retriever.retrieve(
        query="GPIO48 引脚复用",
        knowledge_base_ids=[kb1.id, kb2.id, kb_other_model.id],
        options=RetrievalOptions(top_k=5, mode="hybrid", expand_parents=True),
    )

    assert isinstance(bundle, EvidenceBundle)
    # Query 向量只算一次，异构模型 KB 被告警跳过
    assert len(embeddings.query_calls) == 1
    assert any("异构模型库" in w for w in bundle.retrieval_meta["warnings"])
    # 验证强制带上各自 generation
    assert {
        "knowledge_base_id": kb1.id,
        "embedding_model_id": "fake-embed-v1",
        "generation": 2,
    } in store.dense_filters
    assert {
        "knowledge_base_id": kb2.id,
        "embedding_model_id": "fake-embed-v1",
        "generation": 1,
    } in store.dense_filters

    # 命中了 3 个子块，且保留了双路分数与 RRF
    assert len(bundle.evidence_chunks) == 3
    top = bundle.evidence_chunks[0]
    assert top.chunk_id == ch1[0].id
    assert top.dense_score == 0.92
    assert top.dense_rank == 1
    assert top.sparse_rank == 1
    assert top.rrf_score is not None and top.rrf_score > 0

    # ch1[0] 和 ch1[1] 属于同一父块 p1，应去重合并为 1 个父块上下文（共 2 个父块）
    assert len(bundle.context_blocks) == 2
    p1_blk = next(b for b in bundle.context_blocks if b.parent_id == p1.id)
    assert p1_blk.content == parent1_text
    assert set(p1_blk.hit_child_seqs) == {ch1[0].sequence, ch1[1].sequence}
    assert bundle.citations[0].parent_content == parent1_text
    assert bundle.graph_triples == []
    assert bundle.graph_summary == ""


def test_budget_merge_falls_back_to_complete_child_when_parent_too_large(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(
        name="预算测试库",
        created_by="u1",
        embedding_model_id="fake-embed-v1",
        active_generation=1,
    )
    db_session.add(kb)
    db_session.flush()

    long_parent = "长父块前缀。" + ("冗余背景说明。" * 80)
    short_child = "核心结论：超时阈值设置为 15 秒。"
    src, parent, children = _seed_parent_and_children(
        db_session,
        kb_id=kb.id,
        filename="timeout.md",
        parent_text=long_parent,
        children_texts=[short_child],
        page=3,
    )
    db_session.commit()

    store = _FakeHybridStore()
    store.upsert(
        records=[
            {
                "id": "rec-1",
                "knowledge_base_id": kb.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 1,
                "source_id": src.id,
                "chunk_id": children[0].id,
                "content": children[0].content,
                "dense_score": 0.95,
            }
        ]
    )

    retriever = KnowledgeRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        settings=make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4),
    )
    # 预算设为 220 字符：装不下 500+ 字符的父块，但足够完整装下子块
    bundle = retriever.retrieve(
        query="超时阈值",
        knowledge_base_ids=[kb.id],
        options=RetrievalOptions(top_k=3, budget_chars=220, expand_parents=True),
    )
    assert len(bundle.context_blocks) == 1
    blk = bundle.context_blocks[0]
    assert blk.truncated is True
    assert blk.content == short_child
    assert bundle.context_chars <= 220
    assert len(build_context_text(bundle.context_blocks)) == bundle.context_chars
