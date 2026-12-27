"""WeKnora 图谱复刻测试：单阶段抽取、噪声过滤、度数排序、Ego/详情、向导 API 与 Neo4j。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.app.api import graph as graph_api
from backend.app.config import get_settings as app_get_settings
from backend.app.services.graph_rag import (
    ExtractConfig,
    ModelDeclinedError,
    MySQLGraphStore,
    Neo4jGraphStore,
    build_weknora_graph_messages,
    extract_source_graph,
    get_graph_backend_name,
    get_graph_store,
    is_noise_entity_name,
    parse_weknora_graph_json,
    select_graph_chunks,
)
from backend.db.graph_models import KgEntity
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role
from tests.conftest import make_test_settings


def _seed_doc(
    session: Session,
    *,
    kb_id: str,
    filename: str,
    contents: list[str],
    status: str = "ready",
) -> tuple[KnowledgeSource, list[KnowledgeChunk]]:
    src = KnowledgeSource(
        knowledge_base_id=kb_id,
        filename=filename,
        source_sha256=f"{kb_id}-{filename}".ljust(64, "0")[:64],
        artifact_path=f"kb:{kb_id}/{filename}",
        status=status,
    )
    session.add(src)
    session.flush()
    chunks = []
    for i, text in enumerate(contents):
        c = KnowledgeChunk(
            source_id=src.id,
            sequence=i,
            start_offset=0,
            end_offset=len(text),
            content=text,
            chunk_role="child",
            page=i + 1,
        )
        session.add(c)
        chunks.append(c)
    session.flush()
    return src, chunks


def test_noise_filter_and_select_graph_chunks() -> None:
    assert is_noise_entity_name("\\n")
    assert is_noise_entity_name("\\r")
    assert is_noise_entity_name("%d")
    assert is_noise_entity_name("%s")
    assert is_noise_entity_name("...")
    assert not is_noise_entity_name("ESP32-S3")
    assert not is_noise_entity_name("正点原子")

    img_only = KnowledgeChunk(
        source_id="s1",
        sequence=0,
        start_offset=0,
        end_offset=20,
        content="![fig](a.png) <image>cap</image>",
        chunk_role="child",
    )
    real = KnowledgeChunk(
        source_id="s1",
        sequence=1,
        start_offset=20,
        end_offset=40,
        content="ESP32-S3 支持 SPI 与 I2C。",
        chunk_role="child",
    )
    selected = select_graph_chunks([img_only, real])
    assert selected == [real]


def test_parse_weknora_single_stage_json_and_declined_vs_truncated() -> None:
    raw = """```json
    [
      {"entity": "ESP32-S3", "entity_attributes": ["双核 LX7", "支持 Wi-Fi"]},
      {"entity": "ESP32-S3", "entity_attributes": ["支持 BLE 5.0", "双核 LX7"]},
      {"entity": "\\n", "entity_attributes": ["noise"]},
      {"entity": "XL9555", "entity_attributes": ["IO 扩展芯片"]},
      {"entity1": "ESP32-S3", "entity2": "XL9555", "relation": "Connects"},
      {"entity1": "ESP32-S3", "entity2": "ESP32-S3", "relation": "SelfLoop"}
    ]
    ```"""
    nodes, rels = parse_weknora_graph_json(raw, finish_reason="stop")
    assert len(nodes) == 2
    esp = next(n for n in nodes if n["name"] == "ESP32-S3")
    assert esp["attributes"] == ["双核 LX7", "支持 Wi-Fi", "支持 BLE 5.0"]
    assert len(rels) == 1
    assert rels[0]["relation"] == "Connects"

    # 纯自然语言拒答 + 正常结束 -> ModelDeclinedError（可跳过）
    with pytest.raises(ModelDeclinedError):
        parse_weknora_graph_json("抱歉，当前片段仅为目录，无法提取实体。", finish_reason="stop")

    # 纯文本但 finish_reason=length -> 普通 ValueError（截断可重试）
    with pytest.raises(ValueError) as exc_info:
        parse_weknora_graph_json("Step 1 analyzing text...", finish_reason="length")
    assert not isinstance(exc_info.value, ModelDeclinedError)


def test_build_weknora_messages_with_custom_config() -> None:
    cfg = ExtractConfig(
        enabled=True,
        tags=["Uses", "Supports"],
        custom_instructions="Focus on hardware peripherals.",
        text="ESP32-S3 uses SPI.",
        nodes=[{"name": "ESP32-S3", "attributes": ["MCU"]}],
        relations=[{"node1": "ESP32-S3", "node2": "SPI", "type": "Uses"}],
    )
    msgs = build_weknora_graph_messages("GPIO connects to LED.", cfg)
    assert msgs[0]["role"] == "system"
    assert "Focus on hardware peripherals." in msgs[0]["content"]
    assert '"Uses"' in msgs[0]["content"]
    assert "ESP32-S3 uses SPI." in msgs[0]["content"]
    assert "GPIO connects to LED." in msgs[1]["content"]


def test_single_stage_extraction_declined_skip_and_mysql_overview_degree_sort(
    db_session: Session,
) -> None:
    kb = KnowledgeBase(name="度数排序测试库", created_by="u1")
    db_session.add(kb)
    db_session.flush()
    src, _ = _seed_doc(
        db_session,
        kb_id=kb.id,
        filename="hw.pdf",
        contents=[
            "本页为目录说明与版本修订记录，仅概述手册章节结构与适用范围，不含硬件器件参数。",
            "ESP32-S3 连接 XL9555 与 OLED 与 LED 与 UART。",
        ],
    )

    def _invoke_msg(msgs: list[dict[str, str]]) -> tuple[str, str | None]:
        user_text = msgs[-1]["content"]
        if "目录" in user_text:
            return "抱歉，这是目录页没有实体", "stop"
        return (
            json.dumps(
                [
                    {"entity": "ESP32-S3", "entity_attributes": ["主控芯片", "240MHz"]},
                    {"entity": "XL9555", "entity_attributes": ["IO扩展"]},
                    {"entity": "OLED", "entity_attributes": ["显示屏"]},
                    {"entity": "LED", "entity_attributes": ["指示灯"]},
                    {"entity": "UART", "entity_attributes": ["串口"]},
                    {"entity1": "ESP32-S3", "entity2": "XL9555", "relation": "Uses"},
                    {"entity1": "ESP32-S3", "entity2": "OLED", "relation": "Uses"},
                    {"entity1": "ESP32-S3", "entity2": "LED", "relation": "Uses"},
                    {"entity1": "ESP32-S3", "entity2": "UART", "relation": "Supports"},
                ],
                ensure_ascii=False,
            ),
            "stop",
        )

    stats = extract_source_graph(
        db_session,
        knowledge_base_id=kb.id,
        source_id=src.id,
        invoke_fn=lambda _: "[]",
        invoke_messages_fn=_invoke_msg,
        chunk_ratio=1.0,
    )
    assert stats["chunks_processed"] == 1
    assert stats["chunks_declined"] == 1
    assert stats["chunks_failed"] == 0

    store = MySQLGraphStore(db_session)
    # limit=2 时必须优先返回度数最高的 ESP32-S3
    ov = store.get_overview(knowledge_base_id=kb.id, limit=2)
    assert ov["entities"][0]["name"] == "ESP32-S3"
    assert ov["entities"][0]["link_count"] == 4
    assert ov["entities"][0]["attributes"] == ["主控芯片", "240MHz"]
    assert ov["stats"]["total_entities"] == 5
    assert ov["stats"]["total_relations"] == 4
    assert ov["stats"]["visible_entities"] == 2

    # Ego 子图与详情抽屉接口
    esp_id = ov["entities"][0]["id"]
    ego = store.get_ego_subgraph(knowledge_base_id=kb.id, entity_id=esp_id, hops=1)
    assert ego["meta"]["mode"] == "ego"
    assert len(ego["entities"]) == 5
    assert len(ego["relations"]) == 4

    detail = store.get_entity_detail(knowledge_base_id=kb.id, entity_id=esp_id)
    assert detail is not None
    assert detail["entity"]["name"] == "ESP32-S3"
    assert len(detail["out_relations"]) == 4
    assert len(detail["source_chunks"]) == 1

    # 对齐 WeKnora 种子排序：精确匹配/更短名称优先
    sub = store.search_subgraph(knowledge_base_id=kb.id, query_terms=["LED"], hops=1)
    assert sub["entities"][0]["name"] == "LED"


def test_neo4j_store_and_dual_backend_factory(db_session: Session) -> None:
    s_mysql = make_test_settings(neo4j_enable=False)
    assert get_graph_backend_name(s_mysql) == "mysql"
    assert isinstance(get_graph_store(db_session, s_mysql), MySQLGraphStore)

    queries: list[str] = []

    class _FakeRecord:
        def __init__(self, data: dict[str, Any]) -> None:
            self._data = data

        def get(self, key: str, default: Any = None) -> Any:
            return self._data.get(key, default)

        def __getitem__(self, key: str) -> Any:
            return self._data[key]

    class _FakeResult:
        def __init__(self, records: list[_FakeRecord]) -> None:
            self._records = records

        def consume(self) -> None:
            return None

        def single(self) -> _FakeRecord | None:
            return self._records[0] if self._records else None

        def __iter__(self):
            return iter(self._records)

    class _FakeNode:
        def __init__(self, eid: str, props: dict[str, Any]) -> None:
            self.element_id = eid
            self._props = props

        def items(self):
            return self._props.items()

        def __getitem__(self, key: str) -> Any:
            return self._props[key]

    class _FakeRel:
        def __init__(self, eid: str, rtype: str, s: _FakeNode, t: _FakeNode) -> None:
            self.element_id = eid
            self.type = rtype
            self.start_node = s
            self.end_node = t

        def items(self):
            return {"weight": 8.0, "chunks": ["c1"]}.items()

    n1 = _FakeNode("n1", {"name": "ESP32-S3", "attributes": ["MCU"], "chunks": ["c1"]})
    n2 = _FakeNode("n2", {"name": "SPI", "attributes": ["Bus"], "chunks": ["c1"]})
    r1 = _FakeRel("r1", "Uses", n1, n2)

    class _FakeTx:
        def run(self, query: str, params: dict[str, Any] | None = None) -> _FakeResult:
            del params
            queries.append(query)
            if "failedBatches" in query:
                return _FakeResult([
                    _FakeRecord(
                        {"failedBatches": 0, "failedOperations": 0, "wasTerminated": False}
                    )
                ])
            if "deleted_rels" in query:
                return _FakeResult([_FakeRecord({"deleted_rels": 1})])
            if "deleted_ents" in query:
                return _FakeResult([_FakeRecord({"deleted_ents": 2})])
            if "RETURN count(n)" in query or "RETURN count(r)" in query:
                return _FakeResult([_FakeRecord({"c": 2})])
            if "RETURN n, deg" in query:
                return _FakeResult([
                    _FakeRecord({"n": n1, "deg": 1}),
                    _FakeRecord({"n": n2, "deg": 1}),
                ])
            if "RETURN a, r, b" in query:
                return _FakeResult([_FakeRecord({"a": n1, "r": r1, "b": n2})])
            if "RETURN s, rel, t" in query:
                return _FakeResult([_FakeRecord({"s": n1, "rel": r1, "t": n2})])
            if "RETURN n, COUNT" in query:
                return _FakeResult([_FakeRecord({"n": n1, "deg": 1})])
            if "RETURN r, m" in query:
                return _FakeResult([_FakeRecord({"r": r1, "m": n2})])
            return _FakeResult([])

    class _FakeNeoSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def execute_write(self, fn):
            return fn(_FakeTx())

        def execute_read(self, fn):
            return fn(_FakeTx())

    class _FakeDriver:
        def session(self):
            return _FakeNeoSession()

    s_neo = make_test_settings(neo4j_enable=True)
    assert get_graph_backend_name(s_neo) == "neo4j"
    store = get_graph_store(db_session, s_neo, driver=_FakeDriver())
    assert isinstance(store, Neo4jGraphStore)

    kb_id = "kb-1234-abcd"
    saved = store.save_chunk_graph(
        knowledge_base_id=kb_id,
        source_id="src-1",
        chunk_id="c1",
        entities=[
            {"name": "ESP32-S3", "attributes": ["MCU"]},
            {"name": "SPI", "attributes": ["Bus"]},
        ],
        relations=[{"node1": "ESP32-S3", "node2": "SPI", "relation": "Uses"}],
    )
    assert saved == {"entities_saved": 2, "relations_saved": 1}
    assert any("apoc.merge.node" in q for q in queries)
    assert any("apoc.merge.relationship" in q for q in queries)

    ov = store.get_overview(knowledge_base_id=kb_id)
    assert ov["meta"]["backend"] == "neo4j"
    assert len(ov["entities"]) == 2
    assert len(ov["relations"]) == 1

    sub = store.search_subgraph(knowledge_base_id=kb_id, query_terms=["ESP32"], hops=1)
    assert sub["meta"]["backend"] == "neo4j"
    assert len(sub["relations"]) == 1

    det = store.get_entity_detail(knowledge_base_id=kb_id, entity_id="n1")
    assert det is not None and det["entity"]["name"] == "ESP32-S3"

    deleted = store.delete_source_graph(knowledge_base_id=kb_id, source_id="src-1")
    assert deleted == {"deleted_entities": 2, "deleted_relations": 1}

    store.clear_kb_graph(knowledge_base_id=kb_id)
    assert any("apoc.periodic.iterate" in q for q in queries)


def test_graph_wizard_ego_and_detail_apis(
    client: TestClient,
    db_session: Session,
    user_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_settings = make_test_settings(deepseek_api_key="sk-fake")
    client.app.dependency_overrides[app_get_settings] = lambda: test_settings  # type: ignore[attr-defined]

    class _FakeWizardModel:
        def invoke(self, messages):
            text = str(messages)

            class _R:
                response_metadata = {"finish_reason": "stop"}

            if "randomly generate a text" in text:
                _R.content = "ESP32-S3 connects to XL9555 via I2C."  # type: ignore[attr-defined]
            else:
                _R.content = json.dumps(  # type: ignore[attr-defined]
                    [
                        {"entity": "ESP32-S3", "entity_attributes": ["MCU"]},
                        {"entity": "XL9555", "entity_attributes": ["IO Expander"]},
                        {"entity1": "ESP32-S3", "entity2": "XL9555", "relation": "Uses"},
                    ]
                )
            return _R()

    monkeypatch.setattr(graph_api, "create_model", lambda **kwargs: _FakeWizardModel())

    _, headers = user_factory("wiz_owner", role=Role.uploader)
    kb_id = client.post(
        "/api/knowledge-bases", json={"name": "向导测试库"}, headers=headers
    ).json()["id"]

    # 虚构标签（fabri-tag）
    r_tags = client.post(f"/api/knowledge-bases/{kb_id}/graph/extract/fabri-tag", headers=headers)
    assert r_tags.status_code == 200
    assert len(r_tags.json()["tags"]) >= 2

    # 虚构文本（fabri-text）
    r_txt = client.post(
        f"/api/knowledge-bases/{kb_id}/graph/extract/fabri-text",
        json={"tags": ["Uses"]},
        headers=headers,
    )
    assert r_txt.status_code == 200
    assert "ESP32-S3" in r_txt.json()["text"]

    # 文本关系（text-relation）
    r_ext = client.post(
        f"/api/knowledge-bases/{kb_id}/graph/extract/text-relation",
        json={"text": "ESP32-S3 connects to XL9555.", "tags": ["Uses"]},
        headers=headers,
    )
    assert r_ext.status_code == 200
    assert len(r_ext.json()["nodes"]) == 2
    assert r_ext.json()["relations"][0]["type"] == "Uses"

    # 保存 ExtractConfig
    r_cfg = client.put(
        f"/api/knowledge-bases/{kb_id}/graph-config",
        json={
            "graph_enabled": True,
            "extraction_mode": "single_stage",
            "graph_hops": 2,
            "graph_chunk_ratio": 0.3,
            "tags": ["Uses"],
            "text": r_txt.json()["text"],
            "nodes": r_ext.json()["nodes"],
            "relations": r_ext.json()["relations"],
            "custom_instructions": "Keep chip names verbatim.",
        },
        headers=headers,
    )
    assert r_cfg.status_code == 200
    body = r_cfg.json()
    assert body["extraction_mode"] == "single_stage"
    assert body["graph_backend"] == "mysql"
    assert body["tags"] == ["Uses"]

    # 写入一个测试实体并验证 /graph/ego 与 /graph/entities/{id}
    ent = KgEntity(
        knowledge_base_id=kb_id,
        name="ESP32-S3",
        entity_type="Product",
        attributes=["Dual-core MCU"],
        description="Dual-core MCU",
    )
    db_session.add(ent)
    db_session.commit()

    r_ego = client.get(
        f"/api/knowledge-bases/{kb_id}/graph/ego",
        params={"entity_id": ent.id},
        headers=headers,
    )
    assert r_ego.status_code == 200
    assert r_ego.json()["entities"][0]["name"] == "ESP32-S3"

    r_det = client.get(
        f"/api/knowledge-bases/{kb_id}/graph/entities/{ent.id}",
        headers=headers,
    )
    assert r_det.status_code == 200
    assert r_det.json()["entity"]["attributes"] == ["Dual-core MCU"]


def test_ext5_attributes_migration_upgrade_downgrade(tmp_path) -> None:
    db_file = tmp_path / "ext5_mig.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    root = tmp_path.cwd()
    # 可靠定位仓库根目录下的 alembic.ini
    import pathlib

    repo_root = pathlib.Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    del root

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    try:
        cols = {c["name"] for c in inspect(eng).get_columns("kg_entity")}
    finally:
        eng.dispose()
    assert "attributes" in cols

    command.downgrade(cfg, "-1")
    eng = create_engine(db_url)
    try:
        cols_prev = {c["name"] for c in inspect(eng).get_columns("kg_entity")}
    finally:
        eng.dispose()
    assert "attributes" not in cols_prev
