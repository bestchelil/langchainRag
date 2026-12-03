import pytest

from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError


def test_uses_explicit_collection_and_never_falls_back(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            self.name = kwargs
        def has_collection(self, name):
            return False
    monkeypatch.setattr("backend.app.services.isolated_milvus.MilvusClient", Client)
    backend = IsolatedMilvusBackend(uri="http://test", collection_name="isolated_only", dimension=3)
    try:
        backend._require_collection()
    except IsolatedMilvusError as exc:
        assert str(exc) == "isolated collection does not exist"
    else:
        raise AssertionError("missing collection must fail closed")


@pytest.mark.parametrize("vector,top_k,filters", [
    ([1.0, 0.0], 1, {"knowledge_base_id": "k", "embedding_model_id": "m"}),
    ([float("nan"), 0.0, 0.0], 1, {"knowledge_base_id": "k", "embedding_model_id": "m"}),
    ([True, 0.0, 0.0], 1, {"knowledge_base_id": "k", "embedding_model_id": "m"}),
    ([1.0, 0.0, 0.0], 101, {"knowledge_base_id": "k", "embedding_model_id": "m"}),
    ([1.0, 0.0, 0.0], 1, {"knowledge_base_id": "k\n", "embedding_model_id": "m"}),
    ([1.0, 0.0, 0.0], 1, {"knowledge_base_id": "k"}),
])
def test_invalid_search_rejected_before_backend(monkeypatch, vector, top_k, filters):
    class Client:
        def __init__(self, **kwargs):
            pass

        def has_collection(self, name):
            pytest.fail("invalid input must be rejected before backend access")

    monkeypatch.setattr("backend.app.services.isolated_milvus.MilvusClient", Client)
    backend = IsolatedMilvusBackend(uri="http://test", collection_name="isolated", dimension=3)
    with pytest.raises(IsolatedMilvusError):
        backend.search(vector=vector, top_k=top_k, filters=filters)


def test_filter_values_are_escaped(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            pass
        def has_collection(self, name):
            return True
        def search(self, **kwargs):
            self.kwargs = kwargs
            return [[]]
    client = Client()
    monkeypatch.setattr(
        "backend.app.services.isolated_milvus.MilvusClient", lambda **kwargs: client
    )
    backend = IsolatedMilvusBackend(uri="http://test", collection_name="isolated", dimension=3)
    assert backend.search(vector=[1.0, 0.0, 0.0], top_k=2, filters={
        "knowledge_base_id": 'kb"x', "embedding_model_id": "model\\x"
    }) == []
    assert 'kb\\"x' in client.kwargs["filter"]
    assert "model\\\\x" in client.kwargs["filter"]
