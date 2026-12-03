"""Reranker service: external Cross-Encoder /rerank API with local MMR diversity fallback."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from backend.app.config import Settings
from backend.app.services.tokenizer_zh import tokenize_zh

logger = logging.getLogger(__name__)


class RerankError(RuntimeError):
    """External rerank call failed."""


def _token_set(text: str) -> set[str]:
    tokens = tokenize_zh(text)
    if tokens:
        return set(tokens)
    return {ch for ch in text.lower() if not ch.isspace()}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def mmr_rerank(
    hits: list[dict[str, Any]],
    *,
    top_k: int,
    lambda_mult: float = 0.7,
) -> list[dict[str, Any]]:
    """Greedy Maximum Marginal Relevance reranking over candidate hits."""
    if not hits or top_k <= 0:
        return []
    if len(hits) <= 1:
        return [dict(h) for h in hits[:top_k]]

    scores = [float(h.get("rrf_score", h.get("score", 0.0)) or 0.0) for h in hits]
    max_s = max(scores)
    min_s = min(scores)
    span = max_s - min_s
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

    result = []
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


def rerank_hits(
    query: str,
    hits: list[dict[str, Any]],
    *,
    top_k: int,
    settings: Settings,
    http_post: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Rerank candidate hits via external Cross-Encoder API or local MMR fallback."""
    if not hits or top_k <= 0:
        return []
    if not settings.rerank_enabled or not settings.rerank_base_url.strip():
        return mmr_rerank(hits, top_k=top_k, lambda_mult=settings.mmr_lambda)

    endpoint = settings.rerank_base_url.rstrip("/")
    if not endpoint.endswith("/rerank"):
        endpoint = f"{endpoint}/rerank"
    headers = {"Content-Type": "application/json"}
    if settings.rerank_api_key:
        headers["Authorization"] = f"Bearer {settings.rerank_api_key}"
    payload = {
        "model": settings.rerank_model,
        "query": query,
        "documents": [str(h.get("content", "")) for h in hits],
        "top_n": min(top_k, len(hits)),
    }
    post_fn = http_post or _default_http_post
    try:
        data = post_fn(endpoint, headers, payload)
        results = data.get("results", [])
        reranked: list[dict[str, Any]] = []
        for rank, row in enumerate(results[:top_k], start=1):
            idx = int(row["index"])
            if 0 <= idx < len(hits):
                item = dict(hits[idx])
                item["rerank_score"] = float(row.get("relevance_score", 0.0))
                item["rank"] = rank
                reranked.append(item)
        if reranked:
            return reranked
    except (urllib.error.URLError, TimeoutError, KeyError, TypeError, ValueError) as exc:
        logger.warning("External rerank failed, falling back to MMR: %s", type(exc).__name__)

    return mmr_rerank(hits, top_k=top_k, lambda_mult=settings.mmr_lambda)
