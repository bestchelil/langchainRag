"""Phase 4 端到端测试：入库图谱解耦、删除零残留、/graph 契约对齐与 /api/chat 双溯源。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.chat import get_qa_service
from backend.app.config import get_settings as app_get_settings
from backend.app.services import kb_pipeline
from backend.app.services.graph_rag import MySQLGraphStore, extract_source_graph
from backend.app.services.qa import KnowledgeQAService
from backend.app.services.retrieval import HybridGraphRetriever
from backend.db.graph_models import KgEntity, KgEntityEvidence, KgRelation, KgRelationEvidence
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember, KnowledgeSource
from backend.db.models import Role
from tests.conftest import make_test_settings
from tests.test_chat_and_search_api import _parse_sse, _seed_ready_doc, _StreamingFakeLLM
from tests.test_hybrid_retriever import _FakeEmbeddings, _FakeHybridStore


class _FakeGraphModel:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail

    def invoke(self, messages):
        if self.should_fail:
            raise RuntimeError("LLM rate limit exceeded")
        prompt = str(messages[0])
        if "Extract all entities" in prompt:
            payload = [
                {"title": "Milvus", "type": "Product", "description": "向量数据库"},
                {"title": "BM25", "type": "Concept", "description": "稀疏检索算法"},
            ]
        else:
            payload = [
                {"source": "Milvus", "target": "BM25", "description": "内置支持", "strength": 9}
            ]

        class _Resp:
            content = json.dumps(payload, ensure_ascii=False)

        return _Resp()


def test_upload_with_graph_enabled_and_delete_zero_residue(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = _FakeEmbeddings(dim=4)
    store = _FakeHybridStore()
    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_graph_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    monkeypatch.setattr(kb_pipeline, "create_model", lambda **kwargs: _FakeGraphModel())
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    _, headers = user_factory("graph_owner", role=Role.uploader)
    kb_resp = client.post(
        "/api/knowledge-bases", json={"name": "图谱入库测试库"}, headers=headers
    )
    kb_id = kb_resp.json()["id"]

    cfg_resp = client.put(
        f"/api/knowledge-bases/{kb_id}/graph-config",
        json={
            "graph_enabled": True,
            "extraction_mode": "two_stage",
            "entity_types": ["Product", "Concept"],
            "graph_hops": 2,
        },
        headers=headers,
    )
    assert cfg_resp.status_code == 200

    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("milvus.txt", "Milvus 内置支持 BM25 稀疏检索。".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    src_id = up.json()["id"]

    # 校验来源 graph_status == ready
    src_detail = client.get(f"/api/knowledge-bases/{kb_id}/sources/{src_id}", headers=headers)
    assert src_detail.status_code == 200
    assert src_detail.json()["status"] == "ready"
    assert src_detail.json()["graph_status"] == "ready"

    # 校验 GET /graph 与 POST /graph-search 对齐前端字段契约
    overview = client.get(f"/api/knowledge-bases/{kb_id}/graph", headers=headers)
    assert overview.status_code == 200
    ov_data = overview.json()
    assert len(ov_data["entities"]) == 2
    assert len(ov_data["relations"]) == 1
    assert ov_data["relations"][0]["relation_type"] == "内置支持"
    assert "source_entity_id" in ov_data["relations"][0]
    assert "target_entity_id" in ov_data["relations"][0]
    assert ov_data["stats"]["total_entities"] == 2
    assert ov_data["stats"]["total_relations"] == 1

    gsearch = client.post(
        f"/api/knowledge-bases/{kb_id}/graph-search",
        json={"query": "Milvus", "hops": 2},
        headers=headers,
    )
    assert gsearch.status_code == 200
    gs_data = gsearch.json()
    assert len(gs_data["entities"]) == 2
    assert gs_data["relations"][0]["relation_type"] == "内置支持"
    assert len(gs_data["source_chunks"]) == 1
    assert len(gs_data["triples"]) == 1

    # 删除文档后，实体、关系与两张证据表应全部 0 残留
    del_resp = client.delete(f"/api/knowledge-bases/{kb_id}/sources/{src_id}", headers=headers)
    assert del_resp.status_code == 200

    ov_after = client.get(f"/api/knowledge-bases/{kb_id}/graph", headers=headers).json()
    assert ov_after["entities"] == []
    assert ov_after["relations"] == []
    assert ov_after["stats"]["total_entities"] == 0
    assert ov_after["stats"]["total_relations"] == 0
    assert db_session.scalar(select(KgEntity.id).where(KgEntity.knowledge_base_id == kb_id)) is None
    assert (
        db_session.scalar(select(KgRelation.id).where(KgRelation.knowledge_base_id == kb_id))
        is None
    )
    assert db_session.scalar(select(KgEntityEvidence.id)) is None
    assert db_session.scalar(select(KgRelationEvidence.id)) is None


def test_graph_extraction_failure_does_not_block_rag_ready_status(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    embeddings = _FakeEmbeddings(dim=4)
    store = _FakeHybridStore()
    test_settings = make_test_settings(
        kb_asset_dir=tmp_path / "assets",
        docreader_engine="local",
        embedding_base_url="http://fake-embed.local/v1",
        embedding_api_key="fake-key",
        embedding_model="fake-embed-v1",
        embedding_dim=4,
        isolated_milvus_uri="http://fake-milvus:19530",
        isolated_milvus_collection="kb_graph_fail_col",
    )
    monkeypatch.setattr("backend.app.config.get_settings", lambda: test_settings)
    monkeypatch.setattr(kb_pipeline, "build_kb_embeddings", lambda _s: embeddings)
    monkeypatch.setattr(kb_pipeline, "build_kb_vector_backend", lambda _s: store)
    monkeypatch.setattr(
        kb_pipeline, "create_model", lambda **kwargs: _FakeGraphModel(should_fail=True)
    )
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    _, headers = user_factory("graph_fail_owner", role=Role.uploader)
    kb_resp = client.post(
        "/api/knowledge-bases", json={"name": "容错解耦库"}, headers=headers
    )
    kb_id = kb_resp.json()["id"]
    client.put(
        f"/api/knowledge-bases/{kb_id}/graph-config",
        json={"graph_enabled": True, "entity_types": ["Product"], "graph_hops": 2},
        headers=headers,
    )

    up = client.post(
        f"/api/knowledge-bases/{kb_id}/sources/upload",
        files={"file": ("resilient.txt", "向量索引正常但图谱模型限流。".encode(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    src = db_session.get(KnowledgeSource, up.json()["id"])
    assert src is not None
    assert src.status == "ready"
    assert src.graph_status == "failed"
    assert src.graph_error is not None and "RuntimeError" in src.graph_error


def test_chat_api_rag_plus_graph_sse_and_message_persistence(
    client: TestClient,
    db_session: Session,
    user_factory,
) -> None:
    user, headers = user_factory("chat_graph_user", role=Role.uploader)
    kb = KnowledgeBase(
        name="对话融合库",
        created_by=user.id,
        tenant_id=user.tenant_id,
        embedding_model_id="fake-embed-v1",
        retrieval_config={"graph_enabled": True, "graph_hops": 2, "top_k": 5},
    )
    db_session.add(kb)
    db_session.flush()
    db_session.add(
        KnowledgeBaseMember(
            knowledge_base_id=kb.id,
            user_id=user.id,
            role=KbRole.owner,
        )
    )
    db_session.flush()

    store = _FakeHybridStore()
    src, child = _seed_ready_doc(
        db_session,
        kb_id=kb.id,
        filename="arch.pdf",
        parent_text="KnowledgeQAService 消费 HybridGraphRetriever 输出的 EvidenceBundle。",
        child_text="KnowledgeQAService 消费 HybridGraphRetriever。",
        page=5,
        store=store,
    )

    def _invoke(prompt: str) -> str:
        if "Extract all entities" in prompt:
            return json.dumps([
                {"title": "KnowledgeQAService", "type": "Product", "description": "问答服务"},
                {"title": "HybridGraphRetriever", "type": "Product", "description": "融合检索器"},
            ])
        return json.dumps([
            {
                "source": "KnowledgeQAService",
                "target": "HybridGraphRetriever",
                "description": "消费",
                "strength": 10,
            }
        ])

    extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=_invoke,
        extraction_mode="two_stage",
    )
    db_session.commit()

    fake_llm = _StreamingFakeLLM(["答案由双轨上下文生成", "【arch.pdf · 第5页】。"])
    settings = make_test_settings(embedding_model="fake-embed-v1", embedding_dim=4)
    retriever = HybridGraphRetriever(
        session=db_session,
        embeddings=_FakeEmbeddings(dim=4),
        vector_store=store,
        graph_store=MySQLGraphStore(db_session),
        settings=settings,
    )
    qa_service = KnowledgeQAService(llm=fake_llm, retriever=retriever, settings=settings)
    client.app.dependency_overrides[get_qa_service] = lambda: qa_service  # type: ignore[attr-defined]

    sess_resp = client.post(
        "/api/chat/sessions",
        json={"title": "图谱融合会话", "knowledge_base_ids": [kb.id], "agent_mode": "rag"},
        headers=headers,
    )
    assert sess_resp.status_code == 201
    session_id = sess_resp.json()["id"]

    msg_resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "KnowledgeQAService 依赖什么"},
        headers=headers,
    )
    assert msg_resp.status_code == 200
    events = _parse_sse(msg_resp.text)
    done_ev = next(data for ev, data in events if ev == "done")
    assert done_ev["status"] == "generated"
    assert len(done_ev["graph_triples"]) == 1
    assert done_ev["graph_triples"][0]["source"] == "KnowledgeQAService"
    assert done_ev["graph_triples"][0]["relation"] == "消费"

    # Prompt 确实注入了双轨上下文（文档片段 + 知识图谱关联信息）
    sys_prompt = fake_llm.calls[0][0]["content"]
    assert "【检索到的文档片段】" in sys_prompt
    assert "【知识图谱关联信息】" in sys_prompt
    assert "HybridGraphRetriever" in sys_prompt

    # 历史消息接口持久化并返回 graph_triples
    hist = client.get(f"/api/chat/sessions/{session_id}/messages", headers=headers).json()
    assistant_msg = next(m for m in hist if m["role"] == "assistant")
    assert len(assistant_msg["graph_triples"]) == 1
    assert assistant_msg["citations"][0]["chunk_id"] == child.id
