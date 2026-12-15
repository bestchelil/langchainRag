"""Explicit Milvus adapter for the isolated knowledge-vector contract.

The caller must provide a dedicated collection name. This adapter never falls
back to the legacy collection and never creates a collection implicitly.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from pymilvus import DataType, Function, FunctionType, MilvusClient

from backend.app.services.tokenizer_zh import tokenize_zh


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

    def ensure_collection(self) -> None:
        """Idempotently create isolated dense + BM25 sparse collection."""
        if self._client.has_collection(self.collection_name):
            return
        schema = self._client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field("knowledge_base_id", DataType.VARCHAR, max_length=36)
        schema.add_field("embedding_model_id", DataType.VARCHAR, max_length=128)
        schema.add_field("generation", DataType.INT64)
        schema.add_field("source_id", DataType.VARCHAR, max_length=36)
        schema.add_field("chunk_id", DataType.VARCHAR, max_length=36)
        schema.add_field("content", DataType.VARCHAR, max_length=65535)
        schema.add_field(
            "content_tokens",
            DataType.VARCHAR,
            max_length=65535,
            enable_analyzer=True,
            analyzer_params={"tokenizer": "standard"},
        )
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=self.dimension)
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_function(
            Function(
                name="bm25_fn",
                function_type=FunctionType.BM25,
                input_field_names=["content_tokens"],
                output_field_names=["sparse"],
            )
        )
        index_params = self._client.prepare_index_params()
        index_params.add_index(field_name="vector", index_type="AUTOINDEX", metric_type="COSINE")
        index_params.add_index(
            field_name="sparse",
            index_type="SPARSE_INVERTED_INDEX",
            metric_type="BM25",
        )
        self._client.create_collection(
            collection_name=self.collection_name, schema=schema, index_params=index_params
        )

    def _require_collection(self) -> None:
        if not self._client.has_collection(self.collection_name):
            raise IsolatedMilvusError("isolated collection does not exist")

    def _build_filter_expr(self, filters: Mapping[str, str | int]) -> str:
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
        clauses = [
            f"{key} == {self._escape(str(filters[key]))}"
            for key in ("knowledge_base_id", "embedding_model_id")
        ]
        if "generation" in filters:
            gen = filters["generation"]
            if isinstance(gen, bool) or not isinstance(gen, int) or gen <= 0:
                raise IsolatedMilvusError("generation filter must be a positive integer")
            clauses.append(f"generation == {int(gen)}")
        return " and ".join(clauses)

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
            if not isinstance(vector, (list, tuple)):
                raise IsolatedMilvusError("vector dimension mismatch")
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
                    "content_tokens": str(
                        record.get("content_tokens") or tokenize_zh(str(record["content"]))
                    ),
                    "vector": list(vector),
                }
            )
        if rows:
            self._client.upsert(collection_name=self.collection_name, data=rows)
            # Flush persists writes but does not by itself guarantee search visibility;
            # collection loading and consistency are the caller's responsibility.
            self._client.flush(collection_name=self.collection_name)

    def search(
        self, *, vector: Sequence[float], top_k: int, filters: Mapping[str, str | int]
    ) -> list[dict]:
        self._validate_vector(vector)
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise IsolatedMilvusError("top_k must be between 1 and 100")
        expression = self._build_filter_expr(filters)
        self._require_collection()
        result = self._client.search(
            collection_name=self.collection_name,
            data=[list(vector)],
            anns_field="vector",
            search_params={"metric_type": "COSINE"},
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

    def sparse_search(
        self, *, query_tokens: str, top_k: int, filters: Mapping[str, str | int]
    ) -> list[dict]:
        """BM25 sparse retrieval scoped identically to dense search."""
        if not isinstance(query_tokens, str) or not query_tokens.strip():
            return []
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise IsolatedMilvusError("top_k must be between 1 and 100")
        expression = self._build_filter_expr(filters)
        self._require_collection()
        result = self._client.search(
            collection_name=self.collection_name,
            data=[query_tokens],
            anns_field="sparse",
            search_params={"metric_type": "BM25"},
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

    def delete_source_vectors(self, *, knowledge_base_id: str, source_id: str) -> None:
        """Delete all vectors belonging to one source in this KB."""
        if not knowledge_base_id.strip() or not source_id.strip():
            raise IsolatedMilvusError("knowledge_base_id and source_id are required")
        self._require_collection()
        expr = (
            f"knowledge_base_id == {self._escape(knowledge_base_id)} "
            f"and source_id == {self._escape(source_id)}"
        )
        self._client.delete(collection_name=self.collection_name, filter=expr)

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

    def iter_records(
        self,
        *,
        knowledge_base_id: str | None = None,
        batch_size: int = 200,
    ) -> Iterator[dict[str, Any]]:
        """只读分批扫描隔离集合内记录元数据，供对账脚本核验孤立/过期代数向量。"""
        if not self._client.has_collection(self.collection_name):
            return
        step = max(1, min(int(batch_size), 1000))
        kb_filter = (
            f"knowledge_base_id == {self._escape(knowledge_base_id.strip())}"
            if isinstance(knowledge_base_id, str) and knowledge_base_id.strip()
            else ""
        )
        fields = [
            "id",
            "knowledge_base_id",
            "embedding_model_id",
            "generation",
            "source_id",
            "chunk_id",
        ]

        query_iter_fn = getattr(self._client, "query_iterator", None)
        if callable(query_iter_fn):
            iterator = query_iter_fn(
                collection_name=self.collection_name,
                filter=kb_filter,
                batch_size=step,
                output_fields=fields,
            )
            try:
                while True:
                    batch = iterator.next()  # type: ignore[attr-defined]
                    if not batch:
                        break
                    for row in batch:
                        yield dict(row)
            finally:
                close_fn = getattr(iterator, "close", None)
                if callable(close_fn):
                    close_fn()
            return

        offset = 0
        expr = kb_filter or 'id != ""'
        while True:
            rows = self._client.query(
                collection_name=self.collection_name,
                filter=expr,
                output_fields=fields,
                limit=step,
                offset=offset,
            )
            if not rows:
                break
            for row in rows:
                yield dict(row)
            if len(rows) < step:
                break
            offset += len(rows)

    def delete_by_ids(self, *, ids: Sequence[str], batch_size: int = 200) -> int:
        """按主键集合分批安全删除孤立或过期向量，返回清理条数。"""
        unique_ids = list(dict.fromkeys(str(item).strip() for item in ids if str(item).strip()))
        if not unique_ids or not self._client.has_collection(self.collection_name):
            return 0
        step = max(1, min(int(batch_size), 1000))
        deleted = 0
        for idx in range(0, len(unique_ids), step):
            batch = unique_ids[idx : idx + step]
            self._client.delete(collection_name=self.collection_name, ids=batch)
            deleted += len(batch)
        return deleted
