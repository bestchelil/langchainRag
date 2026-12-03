"""Explicit Milvus adapter for the isolated knowledge-vector contract.

The caller must provide a dedicated collection name. This adapter never falls
back to the legacy collection and never creates a collection implicitly.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from pymilvus import MilvusClient


class IsolatedMilvusError(RuntimeError):
    """The isolated Milvus collection or operation is invalid."""


class IsolatedMilvusBackend:
    def __init__(self, *, uri: str, collection_name: str, dimension: int):
        if not isinstance(uri, str) or not uri.strip():
            raise ValueError("Milvus URI is required")
        if not isinstance(collection_name, str) or not collection_name.strip():
            raise ValueError("Milvus collection name is required")
        if not isinstance(dimension, int) or isinstance(dimension, bool) or dimension <= 0:
            raise ValueError("dimension must be a positive integer")
        self._client = MilvusClient(uri=uri)
        self.collection_name = collection_name
        self.dimension = dimension

    def _require_collection(self) -> None:
        if not self._client.has_collection(self.collection_name):
            raise IsolatedMilvusError("isolated collection does not exist")

    def _validate_vector(self, vector: Sequence[float]) -> None:
        if not isinstance(vector, (list, tuple)) or len(vector) != self.dimension:
            raise IsolatedMilvusError("vector dimension mismatch")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
               for v in vector):
            raise IsolatedMilvusError("vector contains invalid values")

    @staticmethod
    def _escape(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def upsert(self, *, records: Sequence[dict]) -> None:
        self._require_collection()
        rows = []
        for record in records:
            vector = record.get("vector")
            self._validate_vector(vector)
            rows.append(
                {
                    "id": record["id"],
                    "knowledge_base_id": record["knowledge_base_id"],
                    "embedding_model_id": record["embedding_model_id"],
                    "generation": int(record.get("generation", 1)),
                    "source_id": record["source_id"],
                    "chunk_id": record["chunk_id"],
                    "content": record["content"],
                    "vector": list(vector),
                }
            )
        if rows:
            self._client.upsert(collection_name=self.collection_name, data=rows)
            # Flush persists writes but does not by itself guarantee search visibility;
            # collection loading and consistency are the caller's responsibility.
            self._client.flush(collection_name=self.collection_name)

    def search(
        self, *, vector: Sequence[float], top_k: int, filters: dict[str, str | int]
    ) -> list[dict]:
        self._validate_vector(vector)
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise IsolatedMilvusError("top_k must be between 1 and 100")
        allowed_keys = {"knowledge_base_id", "embedding_model_id", "generation"}
        required_keys = {"knowledge_base_id", "embedding_model_id"}
        if not required_keys.issubset(filters) or not set(filters).issubset(allowed_keys):
            raise IsolatedMilvusError("isolated filters are required")
        for key in required_keys:
            value = filters[key]
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 128
                or any(ord(char) < 32 for char in value)
            ):
                raise IsolatedMilvusError("isolated filters are required")
        if "generation" in filters:
            gen = filters["generation"]
            if isinstance(gen, bool) or not isinstance(gen, int) or gen <= 0:
                raise IsolatedMilvusError("generation filter must be a positive integer")
        self._require_collection()
        clauses = [
            f"{key} == {self._escape(str(filters[key]))}"
            for key in ("knowledge_base_id", "embedding_model_id")
        ]
        if "generation" in filters:
            clauses.append(f"generation == {int(filters['generation'])}")
        expression = " and ".join(clauses)
        result = self._client.search(
            collection_name=self.collection_name,
            data=[list(vector)],
            limit=top_k,
            filter=expression,
            output_fields=[
                "knowledge_base_id",
                "embedding_model_id",
                "source_id",
                "chunk_id",
                "content",
            ],
        )
        return [
            {**hit["entity"], "id": hit["id"], "score": hit["distance"]}
            for hit in result[0]
        ]

    def delete_stale_generations(self, *, knowledge_base_id: str, keep_generation: int) -> None:
        """Remove vectors from older generations after CAS promotion."""
        if not isinstance(knowledge_base_id, str) or not knowledge_base_id.strip():
            raise IsolatedMilvusError("knowledge_base_id is required")
        if (
            isinstance(keep_generation, bool)
            or not isinstance(keep_generation, int)
            or keep_generation <= 0
        ):
            raise IsolatedMilvusError("keep_generation must be a positive integer")
        self._require_collection()
        expr = (
            f"knowledge_base_id == {self._escape(knowledge_base_id)} "
            f"and generation != {int(keep_generation)}"
        )
        self._client.delete(collection_name=self.collection_name, filter=expr)
