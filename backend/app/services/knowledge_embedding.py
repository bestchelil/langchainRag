"""用于隔离知识库路径的轻量 OpenAI 兼容 Embedding 客户端。"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from urllib.error import HTTPError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_BATCH_SIZE = 10


class KnowledgeEmbeddingError(RuntimeError):
    """已配置的 Embedding 服务返回了不可用响应。"""


class OpenAICompatibleEmbeddings:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 60,
        batch_size: int = DEFAULT_EMBEDDING_BATCH_SIZE,
    ):
        if not all(
            isinstance(value, str) and value.strip() for value in (base_url, api_key, model)
        ):
            raise ValueError("embedding service is not configured")
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
            raise ValueError("embedding batch_size must be a positive integer")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.batch_size = batch_size

    def _embed(self, inputs: Sequence[str]) -> list[list[float]]:
        if not inputs:
            return []
        request = Request(
            self.base_url + "/embeddings",
            data=json.dumps({"model": self.model, "input": list(inputs)}).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
            if not isinstance(payload, dict):
                raise ValueError("response must be a JSON object")
            rows = payload.get("data")
            if not isinstance(rows, list) or len(rows) != len(inputs):
                raise ValueError("embedding count mismatch")

            indexed_rows: list[tuple[int, list[float]]] = []
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("embedding row must be an object")
                index = row.get("index")
                if isinstance(index, bool) or not isinstance(index, int):
                    raise ValueError("embedding row has an invalid index")
                embedding = row.get("embedding")
                if not isinstance(embedding, list):
                    raise ValueError("embedding row has invalid embedding")
                indexed_rows.append((index, embedding))

            indexes = [index for index, _ in indexed_rows]
            expected_indexes = list(range(len(inputs)))
            if sorted(indexes) != expected_indexes:
                raise ValueError("embedding indexes must be unique and cover all inputs")
            return [embedding for _, embedding in sorted(indexed_rows)]
        except HTTPError as exc:
            detail = ""
            try:
                raw_body = exc.read()
                if raw_body:
                    detail = raw_body.decode("utf-8", errors="replace").strip()[:300]
            except Exception:
                detail = ""
            logger.warning(
                "Embedding HTTP 错误 status=%s batch_len=%d model=%s detail=%s",
                exc.code,
                len(inputs),
                self.model,
                detail or exc.reason,
            )
            msg = f"embedding service returned HTTP {exc.code}"
            if detail:
                msg = f"{msg}: {detail}"
            raise KnowledgeEmbeddingError(msg) from exc
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning(
                "Embedding 请求或响应异常 batch_len=%d model=%s err=%s",
                len(inputs),
                self.model,
                exc,
            )
            raise KnowledgeEmbeddingError(
                f"embedding service returned invalid data: {exc}"
            ) from exc

    def embed_documents(
        self,
        texts: Sequence[str],
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[list[float]]:
        items = list(texts)
        if not items:
            return []
        total = len(items)
        vectors: list[list[float]] = []
        for start in range(0, total, self.batch_size):
            batch = items[start : start + self.batch_size]
            vectors.extend(self._embed(batch))
            if on_progress is not None:
                on_progress(len(vectors), total)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]
