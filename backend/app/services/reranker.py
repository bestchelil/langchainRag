"""重排服务：支持外部 Cross-Encoder /rerank API，并在不可用时回退至本地词级 MMR。

设计要点：
1. 修复原 `_token_set` 直接对 `tokenize_zh()` 返回的空格拼接串做 `set(tokens)`
   导致退化为单字符集合的缺陷（改为按空白切分成词集，再做 Jaccard 相似度）。
2. 提供实现 `RerankerProvider` 协议的 `LocalMMRReranker` 与 `HttpCrossEncoderReranker`，
   并保留 `mmr_rerank` 与 `rerank_hits` 供既有调用方直接复用。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from backend.app.config import Settings
from backend.app.core.ports import RerankerProvider
from backend.app.services.tokenizer_zh import tokenize_zh

logger = logging.getLogger(__name__)


class RerankError(RuntimeError):
    """外部重排服务调用失败。"""


def _token_set(text: str) -> set[str]:
    """将文本转换为词级集合，供 MMR 多样性惩罚计算 Jaccard 相似度。"""
    # tokenize_zh 返回的是空格分隔的词串，必须 split() 后再转 set，
    # 否则 set(str) 会退化成逐个汉字/字符拆解。
    tokens = [tok.lower() for tok in tokenize_zh(text).split() if tok.strip()]
    if tokens:
        return set(tokens)
    return {ch for ch in text.lower() if not ch.isspace()}


def _jaccard(a: set[str], b: set[str]) -> float:
    """计算两个词集合之间的 Jaccard 重合度（0.0 ~ 1.0）。"""
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def mmr_rerank(
    hits: Sequence[Mapping[str, Any]],
    *,
    top_k: int,
    lambda_mult: float = 0.7,
) -> list[dict[str, Any]]:
    """贪心最大边际相关性（MMR）重排：在相关性与文本多样性之间做权衡。"""
    if not hits or top_k <= 0:
        return []
    if len(hits) <= 1:
        single = dict(hits[0])
        default_score = float(single.get("rrf_score", single.get("score", 0.0)) or 0.0)
        single.setdefault("rerank_score", default_score)
        single["rank"] = 1
        return [single]

    scores = [float(h.get("rrf_score", h.get("score", 0.0)) or 0.0) for h in hits]
    max_s = max(scores)
    min_s = min(scores)
    span = max_s - min_s
    # 当候选分数全相等时，保留原始排名顺序作为微弱先验，避免完全退化。
    norm_scores = [
        (s - min_s) / span if span > 1e-12 else 1.0 - (idx * 1e-4)
        for idx, s in enumerate(scores)
    ]
    token_sets = [_token_set(str(h.get("content", ""))) for h in hits]

    selected_indices: list[int] = []
    remaining = list(range(len(hits)))

    while remaining and len(selected_indices) < top_k:
        best_idx = remaining[0]
        best_mmr = float("-inf")
        for idx in remaining:
            rel = norm_scores[idx]
            if not selected_indices:
                div_penalty = 0.0
            else:
                div_penalty = max(
                    _jaccard(token_sets[idx], token_sets[sel]) for sel in selected_indices
                )
            mmr_score = lambda_mult * rel - (1.0 - lambda_mult) * div_penalty
            if mmr_score > best_mmr:
                best_mmr = mmr_score
                best_idx = idx
        selected_indices.append(best_idx)
        remaining.remove(best_idx)

    result: list[dict[str, Any]] = []
    for rank, idx in enumerate(selected_indices, start=1):
        item = dict(hits[idx])
        item["rerank_score"] = norm_scores[idx]
        item["rank"] = rank
        result.append(item)
    return result


def _default_http_post(
    url: str, headers: dict[str, str], payload: dict[str, Any]
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


class LocalMMRReranker:
    """基于词级 Jaccard 的本地 MMR 重排器（零外部依赖，兼作兜底）。"""

    def __init__(self, *, lambda_mult: float = 0.7) -> None:
        self.lambda_mult = lambda_mult

    def rerank(
        self,
        *,
        query: str,
        hits: Sequence[Mapping[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]:
        _ = query  # MMR 依据已有融合分与候选正文相似度计算，无需重复解析 query
        return mmr_rerank(hits, top_k=top_k, lambda_mult=self.lambda_mult)


class HttpCrossEncoderReranker:
    """外部 Cross-Encoder `/rerank` HTTP 适配器，异常时自动回退本地 MMR。"""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        lambda_mult: float = 0.7,
        http_post: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        endpoint = base_url.rstrip("/")
        if endpoint and not endpoint.endswith("/rerank"):
            endpoint = f"{endpoint}/rerank"
        self.endpoint = endpoint
        self.model = model
        self.api_key = api_key
        self.fallback = LocalMMRReranker(lambda_mult=lambda_mult)
        self.http_post = http_post or _default_http_post

    def rerank(
        self,
        *,
        query: str,
        hits: Sequence[Mapping[str, Any]],
        top_k: int,
    ) -> list[dict[str, Any]]:
        if not hits or top_k <= 0:
            return []
        if not self.endpoint:
            return self.fallback.rerank(query=query, hits=hits, top_k=top_k)

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "query": query,
            "documents": [str(h.get("content", "")) for h in hits],
            "top_n": min(top_k, len(hits)),
        }
        try:
            data = self.http_post(self.endpoint, headers, payload)
            results = data.get("results", [])
            reranked: list[dict[str, Any]] = []
            seen_idx: set[int] = set()
            for rank, row in enumerate(results[:top_k], start=1):
                idx = int(row["index"])
                if 0 <= idx < len(hits) and idx not in seen_idx:
                    seen_idx.add(idx)
                    item = dict(hits[idx])
                    item["rerank_score"] = float(row.get("relevance_score", 0.0))
                    item["rank"] = rank
                    reranked.append(item)
            if reranked:
                return reranked
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            logger.warning("外部重排调用失败，已自动降级为本地 MMR: %s", type(exc).__name__)

        return self.fallback.rerank(query=query, hits=hits, top_k=top_k)


def build_reranker(
    settings: Settings,
    *,
    rerank_enabled: bool | None = None,
    http_post: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
) -> RerankerProvider:
    """按配置构造重排器实例（支持知识库级布尔开关覆盖）。"""
    enabled = settings.rerank_enabled if rerank_enabled is None else rerank_enabled
    if enabled and settings.rerank_base_url.strip():
        return HttpCrossEncoderReranker(
            base_url=settings.rerank_base_url,
            model=settings.rerank_model,
            api_key=settings.rerank_api_key,
            lambda_mult=settings.mmr_lambda,
            http_post=http_post,
        )
    return LocalMMRReranker(lambda_mult=settings.mmr_lambda)


def rerank_hits(
    query: str,
    hits: Sequence[Mapping[str, Any]],
    *,
    top_k: int,
    settings: Settings,
    http_post: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """兼容函数入口：使用 Cross-Encoder API 或本地 MMR 重排候选切片。"""
    reranker = build_reranker(settings, http_post=http_post)
    return reranker.rerank(query=query, hits=hits, top_k=top_k)
