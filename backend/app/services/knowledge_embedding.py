"""Small OpenAI-compatible embedding client for the isolated knowledge path."""

from __future__ import annotations

import json
from collections.abc import Sequence
from urllib.request import Request, urlopen


class KnowledgeEmbeddingError(RuntimeError):
    """The configured embedding service returned an unusable response."""


class OpenAICompatibleEmbeddings:
    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float = 60):
        if not all(
            isinstance(value, str) and value.strip() for value in (base_url, api_key, model)
        ):
            raise ValueError("embedding service is not configured")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def _embed(self, inputs: Sequence[str]) -> list[list[float]]:
        request = Request(
            self.base_url + "/embeddings",
            data=json.dumps({"model": self.model, "input": list(inputs)}).encode(),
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
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise KnowledgeEmbeddingError("embedding service returned invalid data") from exc

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]
