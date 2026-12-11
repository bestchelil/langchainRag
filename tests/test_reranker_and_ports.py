"""Phase 3 Step 1 测试：端口协议契约与 Reranker 中文分词修复验证。"""

from __future__ import annotations

import urllib.error

from backend.app.core.ports import (
    EmbeddingProvider,
    HybridVectorStore,
    LLMProvider,
    RerankerProvider,
    VectorStore,
)
from backend.app.services.reranker import (
    HttpCrossEncoderReranker,
    LocalMMRReranker,
    _token_set,
    build_reranker,
    mmr_rerank,
)
from tests.conftest import make_test_settings


def test_ports_expose_phase3_contracts() -> None:
    assert hasattr(EmbeddingProvider, "embed_documents")
    assert hasattr(EmbeddingProvider, "embed_query")
    assert hasattr(VectorStore, "search")
    assert hasattr(HybridVectorStore, "sparse_search")
    assert hasattr(RerankerProvider, "rerank")
    assert hasattr(LLMProvider, "generate")
    assert hasattr(LLMProvider, "stream")


def test_token_set_uses_word_tokens_not_single_characters() -> None:
    tokens = _token_set("知识库检索与向量数据库配置 GPIO48")
    # 必须是词级切分，不应包含空格或退化为纯单字
    assert " " not in tokens
    assert "知识库" in tokens
    assert "向量" in tokens
    assert "gpio48" in tokens
    # 词级不会产生单字碎片（例如“知”“识”“库”单独出现）
    assert "识" not in tokens


def test_mmr_rerank_penalizes_chinese_phrase_redundancy() -> None:
    # 文档0得分最高；文档1与文档0在中文词级高度重复；文档2分数略低但带来新信息。
    hits = [
        {"chunk_id": "c0", "content": "ESP32-S3 的引脚配置和电源供电规范说明", "rrf_score": 0.90},
        {"chunk_id": "c1", "content": "ESP32-S3 的引脚配置与电源供电规范要求", "rrf_score": 0.86},
        {
            "chunk_id": "c2",
            "content": "异步任务队列 Redis 与 Celery 失败重试机制",
            "rrf_score": 0.80,
        },
    ]
    ranked = mmr_rerank(hits, top_k=2, lambda_mult=0.5)
    assert [h["chunk_id"] for h in ranked] == ["c0", "c2"]
    assert ranked[0]["rank"] == 1
    assert ranked[1]["rank"] == 2
    assert "rerank_score" in ranked[0]


def test_cross_encoder_reranker_success_and_fallback() -> None:
    hits = [
        {"chunk_id": "c0", "content": "无关背景介绍", "score": 0.9},
        {"chunk_id": "c1", "content": "核心答案片段", "score": 0.4},
    ]

    def _ok_post(url: str, headers: dict[str, str], payload: dict) -> dict:
        assert url.endswith("/rerank")
        assert headers["Authorization"] == "Bearer test-key"
        assert payload["top_n"] == 2
        return {
            "results": [
                {"index": 1, "relevance_score": 0.98},
                {"index": 0, "relevance_score": 0.12},
            ]
        }

    reranker = HttpCrossEncoderReranker(
        base_url="http://rerank.local/v1",
        model="bge-reranker",
        api_key="test-key",
        http_post=_ok_post,
    )
    res = reranker.rerank(query="核心答案", hits=hits, top_k=2)
    assert [r["chunk_id"] for r in res] == ["c1", "c0"]
    assert res[0]["rerank_score"] == 0.98

    def _fail_post(_url: str, _headers: dict[str, str], _payload: dict) -> dict:
        raise urllib.error.URLError("connection refused")

    fallback_reranker = HttpCrossEncoderReranker(
        base_url="http://rerank.local/v1",
        model="bge-reranker",
        http_post=_fail_post,
    )
    fallback_res = fallback_reranker.rerank(query="核心答案", hits=hits, top_k=2)
    assert [r["chunk_id"] for r in fallback_res] == ["c0", "c1"]


def test_build_reranker_respects_override() -> None:
    settings = make_test_settings(
        rerank_enabled=False,
        rerank_base_url="http://rerank.local/v1",
    )
    assert isinstance(build_reranker(settings), LocalMMRReranker)
    assert isinstance(build_reranker(settings, rerank_enabled=True), HttpCrossEncoderReranker)
