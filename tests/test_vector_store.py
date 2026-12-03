"""vector_store 单测：mock embedding 与 MilvusClient，不联网、不装 Milvus。"""

import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.services import embedding_factory, vector_store
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument


class _FakeEmbedder:
    def embed_documents(self, texts):
        return [[0.1] * 4 for _ in texts]

    def embed_query(self, text):
        return [0.1] * 4


class _FakeMilvusClient:
    def __init__(self):
        self.rows: list[dict] = []
        self.deleted: list[tuple[str, str]] = []
        self.collections: set[str] = set()

    def has_collection(self, name):
        return name in self.collections

    def create_schema(self, **kwargs):
        return self

    def add_field(self, field_name, datatype, **kwargs):
        return self

    def add_function(self, func):
        return self

    def prepare_index_params(self):
        return self

    def add_index(self, **kwargs):
        return self

    def create_collection(self, collection_name, schema, index_params):
        self.collections.add(collection_name)

    def upsert(self, collection_name, data):
        ids = {row["id"] for row in data}
        self.rows[:] = [row for row in self.rows if row["id"] not in ids] + data

    def query_iterator(self, collection_name, filter, output_fields, batch_size, consistency_level):
        import json

        assert consistency_level == "Strong"
        doc_id = json.loads(filter.split(" == ", 1)[1])
        data = [
            {key: row[key] for key in output_fields}
            for row in self.rows
            if row["document_id"] == doc_id
        ]

        class Iterator:
            def next(self):
                batch = data[:batch_size]
                del data[:batch_size]
                return batch

            def close(self):
                pass

        return Iterator()

    def delete(self, collection_name, filter):
        import json

        self.deleted.append((collection_name, filter))
        doc, ids = filter.split(" and id in ")
        doc_id = json.loads(doc.split(" == ", 1)[1])
        ids = json.loads(ids)
        self.rows[:] = [
            row for row in self.rows if row["document_id"] != doc_id or row["id"] not in ids
        ]

    def search(
        self, collection_name, data, limit, output_fields, anns_field=None, search_params=None
    ):
        return [
            [
                {
                    "id": "c1",
                    "distance": 0.93,
                    "entity": {
                        "document_id": "d1",
                        "parent_id": "p1",
                        "seq": 0,
                        "parent_seq": 0,
                        "content": "命中内容",
                    },
                }
            ]
        ]


class VectorStoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(engine)
        cls.factory = sessionmaker(bind=engine, expire_on_commit=False)
        cls.settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            embedding_dim=4,
            milvus_collection="test_chunks",
        )

    def setUp(self):
        with self.factory() as session:
            session.execute(delete(DocumentChunk))
            session.execute(delete(TechnicalDocument))
            session.commit()

    def _make_doc(self, session) -> TechnicalDocument:
        doc = TechnicalDocument(
            filename="a.txt",
            stored_path="unused.txt",
            content_type="text/plain",
            status=DocumentStatus.pending,
            chunk_count=2,
            index_version=1,
            content_hash="hash-a",
        )
        session.add(doc)
        session.commit()
        # 一个父块 + 两个子块（父子块结构；父块不进 Milvus，只有子块入库）
        session.add(
            DocumentChunk(
                id="p1",
                document_id=doc.id,
                seq=0,
                content="父块内容",
                token_count=4,
                chunk_role=ChunkRole.parent,
                parent_id=None,
            )
        )
        session.flush()
        for i in range(2):
            session.add(
                DocumentChunk(
                    document_id=doc.id,
                    seq=i,
                    content=f"分块{i}",
                    token_count=2,
                    chunk_role=ChunkRole.child,
                    parent_id="p1",
                )
            )
        session.commit()
        return doc

    def test_index_document_writes_vectors_and_marks_ready(self):
        client = _FakeMilvusClient()
        with (
            patch.object(vector_store, "get_milvus_client", return_value=client),
            patch.object(embedding_factory, "create_embedding", return_value=_FakeEmbedder()),
        ):
            with self.factory() as session:
                doc = self._make_doc(session)
                result = vector_store.index_document(session, doc, settings=self.settings)

        self.assertEqual(result.status, DocumentStatus.ready)
        self.assertEqual(len(client.rows), 2)  # 只写子块，父块不进 Milvus
        self.assertEqual(client.rows[0]["document_id"], result.id)
        self.assertIn("embedding", client.rows[0])
        self.assertIn("content_tokens", client.rows[0])  # BM25 分词字段
        self.assertEqual(client.rows[0]["parent_id"], "p1")  # 子块携带父块坐标

    def test_invalid_numeric_vectors_are_rejected_before_upsert(self):
        for invalid in (float("nan"), float("inf"), 0.0):
            with self.subTest(invalid=invalid):
                self.setUp()
                client = _FakeMilvusClient()
                with (
                    patch.object(vector_store, "get_milvus_client", return_value=client),
                    patch.object(embedding_factory, "create_embedding", return_value=_FakeEmbedder()),
                    patch.object(_FakeEmbedder, "embed_documents", return_value=[[invalid] * 4] * 2),
                    self.factory() as session,
                ):
                    doc = self._make_doc(session)
                    with self.assertRaisesRegex(vector_store.VectorIndexError, "非有限数或全零"):
                        vector_store.index_document(session, doc, settings=self.settings)
                    self.assertEqual(client.rows, [])
                    self.assertNotEqual(doc.status, DocumentStatus.ready)

    def test_index_document_no_chunks_raises(self):
        with self.factory() as session:
            doc = TechnicalDocument(
                filename="a.txt",
                stored_path="unused.txt",
                content_type="text/plain",
                status=DocumentStatus.pending,
                chunk_count=0,
                index_version=1,
                content_hash="hash-b",
            )
            session.add(doc)
            session.commit()
            with self.assertRaises(vector_store.VectorIndexError):
                vector_store.index_document(session, doc, settings=self.settings)

    def test_index_document_by_id_failure_marks_failed(self):
        def boom(_):
            raise RuntimeError("embedding down")

        with (
            patch.object(vector_store, "get_milvus_client", return_value=_FakeMilvusClient()),
            patch.object(embedding_factory, "create_embedding", return_value=_FakeEmbedder()),
        ):
            with patch.object(_FakeEmbedder, "embed_documents", side_effect=boom):
                with self.factory() as session:
                    doc = self._make_doc(session)
                    with self.assertRaises(vector_store.VectorIndexError):
                        vector_store.index_document_by_id(session, doc.id)
                    failed = session.get(TechnicalDocument, doc.id)
                    assert failed is not None
                    self.assertEqual(failed.status, DocumentStatus.failed)
                    self.assertIsNotNone(failed.error_message)

    def test_dense_search_returns_hits(self):
        client = _FakeMilvusClient()
        with patch.object(vector_store, "get_milvus_client", return_value=client):
            hits = vector_store.dense_search([0.1] * 4, limit=3, settings=self.settings)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["content"], "命中内容")
        self.assertEqual(hits[0]["parent_id"], "p1")
        self.assertAlmostEqual(hits[0]["score"], 0.93)


if __name__ == "__main__":
    unittest.main()
