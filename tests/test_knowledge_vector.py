import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.services.knowledge_vector import (
    KnowledgeVectorError,
    index_knowledge_base,
    search_knowledge_base,
)
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


class FakeEmbeddings:
    def __init__(self, dimension=3):
        self.dimension = dimension

    def embed_documents(self, texts):
        return [[float(i + 1)] * self.dimension for i, _ in enumerate(texts)]

    def embed_query(self, text):
        return [1.0] * self.dimension


class FakeVectorBackend:
    def __init__(self, *, ignore_filters=False):
        self.records = []
        self.filters = []
        self.ignore_filters = ignore_filters

    def upsert(self, *, records):
        self.records = list(records)

    def search(self, *, vector, top_k, filters):
        self.filters.append(dict(filters))
        result = []
        for record in self.records:
            if not self.ignore_filters and (
                not isinstance(record, dict)
                or not all(record.get(key) == value for key, value in filters.items())
            ):
                continue
            result.append({**record, "score": 1.0} if isinstance(record, dict) else record)
        return result[:top_k]


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as db:
        db.add_all(
            [
                KnowledgeBase(id="kb1", name="one", created_by="admin"),
                KnowledgeBase(id="kb2", name="two", created_by="admin"),
            ]
        )
        db.flush()
        db.add_all(
            [
                KnowledgeSource(
                    id="src1",
                    knowledge_base_id="kb1",
                    filename="a.txt",
                    source_sha256="a" * 64,
                    artifact_path="artifact1",
                ),
                KnowledgeSource(
                    id="src2",
                    knowledge_base_id="kb2",
                    filename="b.txt",
                    source_sha256="b" * 64,
                    artifact_path="artifact2",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                KnowledgeChunk(
                    id="c1",
                    source_id="src1",
                    sequence=0,
                    start_offset=0,
                    end_offset=5,
                    content="alpha",
                    locators=[],
                ),
                KnowledgeChunk(
                    id="c2",
                    source_id="src2",
                    sequence=0,
                    start_offset=0,
                    end_offset=4,
                    content="beta",
                    locators=[],
                ),
            ]
        )
        db.commit()
        yield db
    engine.dispose()


def test_indexes_and_searches_only_requested_kb(session):
    vectors = FakeVectorBackend()
    embedder = FakeEmbeddings()
    assert (
        index_knowledge_base(
            session, knowledge_base_id="kb1", embeddings=embedder, backend=vectors,
            dimension=3, embedding_model_id="model-a"
        )
        == 1
    )
    assert [r["knowledge_base_id"] for r in vectors.records] == ["kb1"]
    assert [r["embedding_model_id"] for r in vectors.records] == ["model-a"]
    hits = search_knowledge_base(
        session,
        knowledge_base_id="kb1",
        query="find alpha",
        embeddings=embedder,
        backend=vectors,
        dimension=3, embedding_model_id="model-a",
    )
    assert [(hit.chunk.id, hit.source.id, hit.score) for hit in hits] == [("c1", "src1", 1.0)]
    assert vectors.filters == [{"knowledge_base_id": "kb1", "embedding_model_id": "model-a"}]


def test_search_fails_closed_on_cross_kb_result(session):
    vectors = FakeVectorBackend(ignore_filters=True)
    vectors.records = [
        {
            "chunk_id": "c2",
            "knowledge_base_id": "kb2",
            "source_id": "src2",
            "content": "beta",
            "vector": [1, 1, 1],
        }
    ]
    with pytest.raises(KnowledgeVectorError, match="cross-knowledge"):
        search_knowledge_base(
            session,
            knowledge_base_id="kb1",
            query="test",
            embeddings=FakeEmbeddings(),
            backend=vectors,
            dimension=3, embedding_model_id="model-a",
        )
    assert vectors.filters == [{"knowledge_base_id": "kb1", "embedding_model_id": "model-a"}]


def test_search_fails_closed_on_unscoped_backend_hit(session):
    vectors = FakeVectorBackend(ignore_filters=True)
    vectors.records = [{"chunk_id": "c2", "source_id": "src2", "content": "beta", "score": 1}]
    with pytest.raises(KnowledgeVectorError, match="cross-knowledge|not a member"):
        search_knowledge_base(
            session,
            knowledge_base_id="kb1",
            query="test",
            embeddings=FakeEmbeddings(),
            backend=vectors,
            dimension=3, embedding_model_id="model-a",
        )


def test_dimension_mismatch_rejected_before_backend_write(session):
    vectors = FakeVectorBackend()
    with pytest.raises(KnowledgeVectorError, match="dimension"):
        index_knowledge_base(
            session,
            knowledge_base_id="kb1",
            embeddings=FakeEmbeddings(2),
            backend=vectors,
            dimension=3, embedding_model_id="model-a",
        )
    assert vectors.records == []
    with pytest.raises(KnowledgeVectorError, match="dimension"):
        search_knowledge_base(
            session,
            knowledge_base_id="kb1",
            query="test",
            embeddings=FakeEmbeddings(2),
            backend=vectors,
            dimension=3, embedding_model_id="model-a",
        )
    assert vectors.filters == []


def test_index_only_reads_selected_kb(session):
    vectors = FakeVectorBackend()
    assert (
        index_knowledge_base(
            session,
            knowledge_base_id="kb2",
            embeddings=FakeEmbeddings(),
            backend=vectors,
            dimension=3, embedding_model_id="model-a",
        )
        == 1
    )
    assert [row["chunk_id"] for row in vectors.records] == ["c2"]


@pytest.mark.parametrize("model_id", [None, "", "  ", 123, True])
@pytest.mark.parametrize("operation", ["index", "search"])
def test_invalid_model_identity_rejected_before_backend_or_embedding(session, model_id, operation):
    class NeverEmbed:
        def embed_documents(self, texts):
            pytest.fail("must validate before embedding")

        def embed_query(self, text):
            pytest.fail("must validate before embedding")

    vectors = FakeVectorBackend()
    kwargs = dict(knowledge_base_id="kb1", embeddings=NeverEmbed(), backend=vectors,
                  dimension=3, embedding_model_id=model_id)
    with pytest.raises(ValueError, match="model identity"):
        if operation == "index":
            index_knowledge_base(session, **kwargs)
        else:
            search_knowledge_base(session, query="test", **kwargs)
    assert vectors.records == []
    assert vectors.filters == []


def test_same_dimension_different_model_is_filtered(session):
    vectors = FakeVectorBackend()
    index_knowledge_base(session, knowledge_base_id="kb1", embeddings=FakeEmbeddings(),
                         backend=vectors, dimension=3, embedding_model_id="model-a")
    assert search_knowledge_base(session, knowledge_base_id="kb1", query="test",
                                 embeddings=FakeEmbeddings(), backend=vectors, dimension=3,
                                 embedding_model_id="model-b") == []


@pytest.mark.parametrize("returned_model", [None, "model-b", "", 123])
def test_search_rejects_missing_or_wrong_model_from_backend(session, returned_model):
    vectors = FakeVectorBackend(ignore_filters=True)
    index_knowledge_base(session, knowledge_base_id="kb1", embeddings=FakeEmbeddings(),
                         backend=vectors, dimension=3, embedding_model_id="model-a")
    if returned_model is None:
        del vectors.records[0]["embedding_model_id"]
    else:
        vectors.records[0]["embedding_model_id"] = returned_model
    with pytest.raises(KnowledgeVectorError, match="embedding model"):
        search_knowledge_base(session, knowledge_base_id="kb1", query="test",
                              embeddings=FakeEmbeddings(), backend=vectors, dimension=3,
                              embedding_model_id="model-a")


def test_model_indexes_coexist_in_shared_backend(session):
    class SharedBackend(FakeVectorBackend):
        def upsert(self, *, records):
            by_id = {record["id"]: record for record in self.records}
            by_id.update({record["id"]: record for record in records})
            self.records = list(by_id.values())

    vectors = SharedBackend()
    embedder = FakeEmbeddings()
    index_knowledge_base(
        session, knowledge_base_id="kb1", embeddings=embedder, backend=vectors,
        dimension=3, embedding_model_id="model-a",
    )
    index_knowledge_base(
        session, knowledge_base_id="kb1", embeddings=embedder, backend=vectors,
        dimension=3, embedding_model_id="model-b",
    )
    assert len(vectors.records) == 2
    assert {row["embedding_model_id"] for row in vectors.records} == {"model-a", "model-b"}
    assert vectors.records[0]["id"] != vectors.records[1]["id"]


def test_two_knowledge_bases_remain_isolated_in_shared_backend(session):
    class SharedBackend(FakeVectorBackend):
        def upsert(self, *, records):
            self.records.extend(records)

    vectors = SharedBackend()
    embedder = FakeEmbeddings()
    index_knowledge_base(
        session, knowledge_base_id="kb1", embeddings=embedder, backend=vectors,
        dimension=3, embedding_model_id="model-a",
    )
    index_knowledge_base(
        session, knowledge_base_id="kb2", embeddings=embedder, backend=vectors,
        dimension=3, embedding_model_id="model-a",
    )
    assert {row["knowledge_base_id"] for row in vectors.records} == {"kb1", "kb2"}
    kb1_hits = search_knowledge_base(
        session, knowledge_base_id="kb1", query="alpha", embeddings=embedder,
        backend=vectors, dimension=3, embedding_model_id="model-a",
    )
    assert [hit.chunk.id for hit in kb1_hits] == ["c1"]
    kb2_hits = search_knowledge_base(
        session, knowledge_base_id="kb2", query="beta", embeddings=embedder,
        backend=vectors, dimension=3, embedding_model_id="model-a",
    )
    assert [hit.chunk.id for hit in kb2_hits] == ["c2"]


def test_search_rejects_duplicate_chunk_hits(session):
    vectors = FakeVectorBackend(ignore_filters=True)
    vectors.records = [
        {"chunk_id": "c1", "knowledge_base_id": "kb1", "embedding_model_id": "model-a",
         "source_id": "src1", "content": "alpha", "score": 1.0},
        {"chunk_id": "c1", "knowledge_base_id": "kb1", "embedding_model_id": "model-a",
         "source_id": "src1", "content": "alpha", "score": 0.9},
    ]
    with pytest.raises(KnowledgeVectorError, match="duplicate chunk"):
        search_knowledge_base(
            session, knowledge_base_id="kb1", query="alpha", embeddings=FakeEmbeddings(),
            backend=vectors, dimension=3, embedding_model_id="model-a",
        )


def test_search_rejects_malformed_backend_hit(session):
    vectors = FakeVectorBackend(ignore_filters=True)
    vectors.records = ["not-a-record"]
    with pytest.raises(KnowledgeVectorError, match="malformed hit"): 
        search_knowledge_base(
            session, knowledge_base_id="kb1", query="alpha", embeddings=FakeEmbeddings(),
            backend=vectors, dimension=3, embedding_model_id="model-a",
        )


def test_model_identity_argument_is_mandatory(session):
    kwargs = dict(knowledge_base_id="kb1", embeddings=FakeEmbeddings(),
                  backend=FakeVectorBackend(), dimension=3)
    with pytest.raises(TypeError, match="embedding_model_id"):
        index_knowledge_base(session, **kwargs)
    with pytest.raises(TypeError, match="embedding_model_id"):
        search_knowledge_base(session, query="test", **kwargs)
