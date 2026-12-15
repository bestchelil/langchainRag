"""Phase 4 测试：HybridGraphRetriever 联合召回、跨跳证据与 75-80% / 20-25% 双轨预算。"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from backend.app.services.graph_rag import MySQLGraphStore, extract_source_graph
from backend.app.services.retrieval import (
    HybridGraphRetriever,
    RetrievalOptions,
    allocate_dual_track_budget,
    build_graph_summary,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from tests.conftest import make_test_settings
from tests.test_hybrid_retriever import _FakeEmbeddings, _FakeHybridStore


def _seed_doc(
    session: Session,
    *,
    kb_id: str,
    filename: str,
    parent_text: str,
    child_text: str,
    page: int = 1,
    status: str = "ready",
) -> tuple[KnowledgeSource, KnowledgeChunk, KnowledgeChunk]:
    src = KnowledgeSource(
        knowledge_base_id=kb_id,
        filename=filename,
        source_sha256=f"{kb_id}-{filename}".ljust(64, "0")[:64],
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
    )
    session.add(parent)
    session.flush()

    child = KnowledgeChunk(
        source_id=src.id,
        sequence=1,
        start_offset=0,
        end_offset=len(child_text),
        content=child_text,
        chunk_role="child",
        parent_id=parent.id,
        page=page,
        locators=[{"page": page, "context_header": f"[{filename}]"}],
    )
    session.add(child)
    session.flush()
    return src, parent, child


def test_dual_track_budget_allocation_and_summary_limit() -> None:
    text_b, graph_b = allocate_dual_track_budget(total_budget_chars=4000, has_graph=True)
    assert 3000 <= text_b <= 3200
    assert 800 <= graph_b <= 1000
    assert text_b + graph_b == 4000

    # 无图谱时 100% 回归原文
    assert allocate_dual_track_budget(total_budget_chars=4000, has_graph=False) == (4000, 0)

    triples = [
        {"source": f"Entity{i}", "relation": "关联", "target": f"Target{i}", "weight": float(i)}
        for i in range(1, 30)
    ]
    summary, selected, used = build_graph_summary(triples, max_chars=240)
    assert 0 < used <= 240
    assert len(summary) == used
    assert len(selected) >= 3
    # 高权重排在最前面
    assert "Entity29" in summary


def test_hybrid_graph_retriever_discovers_multihop_chunk_and_applies_dual_budget(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(
        name="融合检索库",
        created_by="u1",
        embedding_model_id="fake-embed-v1",
        retrieval_config={"graph_enabled": True, "graph_hops": 2, "top_k": 5},
    )
    db_session.add(kb)
    db_session.flush()

    # 文档 A：向量命中 AlphaService
    src_a, _, child_a = _seed_doc(
        db_session,
        kb_id=kb.id,
        filename="alpha.md",
        parent_text="AlphaService 对外提供网关鉴权入口，并调用 TokenBroker 签发临时令牌。",
        child_text="AlphaService 调用 TokenBroker 签发临时令牌。",
        page=1,
    )
    # 文档 B：纯向量检索未索引/未直接命中，但图谱 2-hop 串联 TokenBroker -> KeyVault
    src_b, _, child_b = _seed_doc(
        db_session,
        kb_id=kb.id,
        filename="vault.md",
        parent_text="KeyVault 使用国密 SM4 轮换主密钥，支撑 TokenBroker 的签名秘钥安全。",
        child_text="KeyVault 使用国密 SM4 轮换主密钥，支撑 TokenBroker。",
        page=3,
    )
    # 文档 C：未就绪文档（status="indexing"），即使关联图谱也必须被 SQL 校验过滤
    src_c, _, _ = _seed_doc(
        db_session,
        kb_id=kb.id,
        filename="draft.md",
        parent_text="Draft",
        child_text="TokenBroker 草稿尚未索引完成。",
        status="indexing",
    )

    store = _FakeHybridStore()
    store.upsert(
        records=[
            {
                "id": f"vec-{child_a.id}",
                "knowledge_base_id": kb.id,
                "embedding_model_id": "fake-embed-v1",
                "generation": 1,
                "source_id": src_a.id,
                "chunk_id": child_a.id,
                "content": child_a.content,
                "dense_score": 0.92,
                "sparse_score": 3.5,
            }
        ]
    )

    gstore = MySQLGraphStore(db_session)

    def _invoke_a(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "AlphaService", "type": "Product", "description": "入口网关"},
                {"title": "TokenBroker", "type": "Product", "description": "令牌服务"},
            ])
        return json.dumps([
            {
                "source": "AlphaService",
                "target": "TokenBroker",
                "description": "调用",
                "strength": 9,
            }
        ])

    def _invoke_b(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "TokenBroker", "type": "Product", "description": "令牌服务"},
                {"title": "KeyVault", "type": "Resource", "description": "密钥库"},
            ])
        return json.dumps([
            {
                "source": "TokenBroker",
                "target": "KeyVault",
                "description": "托管密钥于",
                "strength": 9,
            }
        ])

    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src_a.id,
        invoke_fn=_invoke_a,
        graph_store=gstore,
    )
    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src_b.id,
        invoke_fn=_invoke_b,
        graph_store=gstore,
    )
    # 给未就绪文档 C 也写图谱，验证检索阶段会拦截非 ready 文档
    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src_c.id,
        invoke_fn=_invoke_a,
        graph_store=gstore,
    )
    db_session.commit()

    settings = make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4)
    retriever = HybridGraphRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        graph_store=gstore,
        settings=settings,
    )

    bundle = retriever.retrieve(
        query="AlphaService 如何管理密钥",
        knowledge_base_ids=[kb.id],
        options=RetrievalOptions(budget_chars=500),
    )

    hit_chunk_ids = {ev.chunk_id for ev in bundle.evidence_chunks}
    assert child_a.id in hit_chunk_ids
    # child_b 未进向量库，完全通过 Graph 2-hop 子图回捞并进入融合结果
    assert child_b.id in hit_chunk_ids
    # 未就绪文档 C 不得进入证据
    assert all(ev.source_id != src_c.id for ev in bundle.evidence_chunks)

    child_b_ev = next(ev for ev in bundle.evidence_chunks if ev.chunk_id == child_b.id)
    assert "graph" in child_b_ev.retrieval_channels
    assert child_b_ev.graph_score is not None

    assert len(bundle.graph_triples) >= 2
    assert "AlphaService" in bundle.graph_summary
    assert "KeyVault" in bundle.graph_summary

    alloc = bundle.retrieval_meta["budget_allocation"]
    assert alloc["graph_quota_chars"] <= int(round(500 * 0.25))
    assert alloc["total_used_chars"] <= 500
    assert bundle.context_chars + len(bundle.graph_summary) <= 500
