"""Phase 3 Step 3 测试：分层澄清门控（query_gate）与 KnowledgeQAService 真流式问答。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from sqlalchemy.orm import Session

from backend.app.services.qa import (
    KnowledgeQAService,
    build_rag_messages,
    evaluate_gate,
    generate_clarifications,
)
from backend.app.services.retrieval import (
    CitationItem,
    ContextBlock,
    EvidenceBundle,
    EvidenceChunk,
)
from tests.conftest import make_test_settings


class _FakeLLM:
    def __init__(
        self,
        *,
        chunks: list[str] | None = None,
        generate_text: str = "",
        fail: bool = False,
    ) -> None:
        self.chunks = chunks or ["你好", "，这是", "答案。"]
        self.generate_text = generate_text
        self.fail = fail
        self.seen_messages: list[list[dict[str, str]]] = []

    def generate(self, messages: Sequence[Mapping[str, str]]) -> str:
        self.seen_messages.append([dict(m) for m in messages])
        if self.fail:
            raise RuntimeError("llm unavailable")
        return self.generate_text

    def stream(self, messages: Sequence[Mapping[str, str]]) -> Iterator[str]:
        self.seen_messages.append([dict(m) for m in messages])
        if self.fail:
            raise RuntimeError("llm stream failed")
        yield from self.chunks


def _sample_bundle(
    *,
    dense_rank: int = 1,
    sparse_rank: int | None = 1,
    same_source: bool = True,
) -> EvidenceBundle:
    ev1 = EvidenceChunk(
        chunk_id="c1",
        source_id="s1",
        knowledge_base_id="kb1",
        filename="manual.pdf",
        sequence=1,
        parent_id="p1",
        parent_sequence=0,
        content="ESP32-S3 GPIO48 控制 RGB LED。",
        page=5,
        dense_rank=dense_rank,
        sparse_rank=sparse_rank,
        rrf_score=0.032,
        score=0.95,
        rank=1,
    )
    ev2 = EvidenceChunk(
        chunk_id="c2",
        source_id="s1" if same_source else "s2",
        knowledge_base_id="kb1",
        filename="manual.pdf" if same_source else "other.pdf",
        sequence=2,
        parent_id="p2",
        parent_sequence=1,
        content="另一条相关描述。",
        page=8,
        dense_rank=2,
        sparse_rank=2,
        rrf_score=0.025,
        score=0.80,
        rank=2,
    )
    blk = ContextBlock(
        block_id="p1",
        parent_id="p1",
        source_id="s1",
        knowledge_base_id="kb1",
        filename="manual.pdf",
        sequence=0,
        content="完整父块：ESP32-S3 GPIO48 引脚接 RGB LED。",
        page=5,
    )
    cit = CitationItem(
        index=1,
        chunk_id="c1",
        source_id="s1",
        knowledge_base_id="kb1",
        filename="manual.pdf",
        page=5,
        sequence=1,
        content="ESP32-S3 GPIO48 控制 RGB LED。",
        parent_content=blk.content,
        score=0.95,
    )
    return EvidenceBundle(
        query="GPIO48 作用",
        knowledge_base_ids=["kb1"],
        evidence_chunks=[ev1, ev2],
        context_blocks=[blk],
        citations=[cit],
        context_chars=len(blk.content),
        budget_chars=4000,
        retrieval_meta={"mode": "hybrid"},
    )


def test_query_gate_deterministic_and_llm_fallback() -> None:
    settings = make_test_settings(gate_doc_concentration_threshold=0.8)

    # 1. 双路排第一 -> 直接放行（不调 LLM）
    d1 = evaluate_gate(
        [{"source_id": "s1", "dense_rank": 1, "sparse_rank": 1, "content": "a"}],
        query_text="q",
        settings=settings,
        llm_provider=_FakeLLM(fail=True),
    )
    assert d1.action == "answer"
    assert d1.source == "dual_consensus"

    # 2. 来源分散（s1/s2 各占 50% < 0.8）-> 触发澄清
    d2 = evaluate_gate(
        [
            {"source_id": "s1", "dense_rank": 1, "sparse_rank": 3, "content": "a"},
            {"source_id": "s2", "dense_rank": 2, "sparse_rank": 1, "content": "b"},
        ],
        query_text="q",
        settings=settings,
        llm_provider=_FakeLLM(fail=True),
    )
    assert d2.action == "clarify"
    assert d2.source == "dispersion"

    # 3. 中间地带 LLM 返回 false -> clarify；LLM 报错 -> 安全回退 answer
    d3 = evaluate_gate(
        [{"source_id": "s1", "dense_rank": 1, "sparse_rank": None, "content": "泛化介绍"}],
        query_text="具体函数名",
        settings=settings,
        llm_provider=_FakeLLM(generate_text='{"confident": false, "reason": "缺少具体函数名"}'),
    )
    assert d3.action == "clarify"
    assert d3.source == "llm"

    d4 = evaluate_gate(
        [{"source_id": "s1", "dense_rank": 1, "sparse_rank": None, "content": "泛化介绍"}],
        query_text="具体函数名",
        settings=settings,
        llm_provider=_FakeLLM(fail=True),
    )
    assert d4.action == "answer"
    assert d4.source == "llm_fallback"

    opts = generate_clarifications(
        "具体函数名",
        [{"content": "lv_example_canvas 示例"}],
        settings=settings,
        llm_provider=_FakeLLM(generate_text='["lv_example_canvas 创建画布", "画布属性设置"]'),
    )
    assert opts == ["lv_example_canvas 创建画布", "画布属性设置"]


def test_qa_service_streams_tokens_clarification_and_fallback(db_session: Session) -> None:
    _ = db_session
    bundle = _sample_bundle(dense_rank=1, sparse_rank=1)
    llm = _FakeLLM(chunks=["GPIO48 ", "用于驱动 ", "RGB LED【manual.pdf · 第5页】。"])
    qa = KnowledgeQAService(
        llm=llm,
        fallback_retrieve=lambda _q, _kbs: bundle,
        settings=make_test_settings(),
    )

    events = list(
        qa.stream_answer(
            query="GPIO48 是做什么的？",
            knowledge_base_ids=["kb1"],
            history=[
                {"role": "user", "content": "之前的问题"},
                {"role": "assistant", "content": "之前的回答"},
            ],
        )
    )
    event_names = [e["event"] for e in events]
    assert event_names == ["citation", "token", "token", "token", "done"]
    assert events[-1]["data"]["status"] == "generated"
    assert "RGB LED" in events[-1]["data"]["answer"]
    # 验证历史与检索上下文均已传入 LLM
    assert len(llm.seen_messages[0]) == 4  # system + 2 history + user
    assert "完整父块" in llm.seen_messages[0][0]["content"]

    # 测试澄清分支
    spread_bundle = _sample_bundle(dense_rank=1, sparse_rank=2, same_source=False)
    qa_clarify = KnowledgeQAService(
        llm=llm,
        fallback_retrieve=lambda _q, _kbs: spread_bundle,
        settings=make_test_settings(
            retrieval_gate_enabled=True,
            gate_doc_concentration_threshold=0.8,
        ),
        clarify_llm=_FakeLLM(
            generate_text='["ESP32-S3 GPIO48 引脚功能", "其他文档中的 GPIO 说明"]'
        ),
    )
    clarify_events = list(qa_clarify.stream_answer(query="GPIO 说明", knowledge_base_ids=["kb1"]))
    assert [e["event"] for e in clarify_events] == ["citation", "clarification", "done"]
    assert clarify_events[-1]["data"]["status"] == "clarification"
    assert len(clarify_events[-1]["data"]["clarifications"]) == 2

    # 测试 LLM 异常降级为 retrieval_only
    qa_broken = KnowledgeQAService(
        llm=_FakeLLM(fail=True),
        fallback_retrieve=lambda _q, _kbs: bundle,
        settings=make_test_settings(),
    )
    err_events = list(qa_broken.stream_answer(query="GPIO48", knowledge_base_ids=["kb1"]))
    assert [e["event"] for e in err_events] == ["citation", "error", "done"]
    assert err_events[-1]["data"]["status"] == "retrieval_only"
    assert err_events[-1]["data"]["error_code"] == "GENERATION_FAILED"


def test_build_rag_messages_includes_graph_summary_when_present() -> None:
    bundle = _sample_bundle()
    bundle.graph_summary = "实体关系: GPIO48 -[控制]-> RGB_LED"
    msgs = build_rag_messages("GPIO48", bundle)
    assert "知识图谱关联信息" in msgs[0]["content"]
    assert "RGB_LED" in msgs[0]["content"]
