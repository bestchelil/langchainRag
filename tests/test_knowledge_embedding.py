import io
import json
import unittest
from unittest.mock import patch

from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)


class _Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return io.BytesIO(self.body)

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class KnowledgeEmbeddingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = OpenAICompatibleEmbeddings(
            base_url="https://embedding.test/v1",
            api_key="test-key",
            model="test-model",
        )

    def _mock_response(self, payload: object) -> _Response:
        return _Response(json.dumps(payload).encode())

    def test_embeddings_are_returned_in_input_order(self) -> None:
        payload = {
            "data": [
                {"index": 1, "embedding": [2.0]},
                {"index": 0, "embedding": [1.0]},
            ]
        }
        with patch(
            "backend.app.services.knowledge_embedding.urlopen",
            return_value=self._mock_response(payload),
        ):
            self.assertEqual(self.client.embed_documents(["first", "second"]), [[1.0], [2.0]])

    def test_missing_or_malformed_json_is_rejected(self) -> None:
        for body in (b"not-json", b"null", b'{"data": ['):
            with self.subTest(body=body), patch(
                "backend.app.services.knowledge_embedding.urlopen",
                return_value=_Response(body),
            ):
                with self.assertRaises(KnowledgeEmbeddingError):
                    self.client.embed_documents(["text"])

    def test_indexes_must_be_unique_and_cover_input_range(self) -> None:
        invalid_payloads = (
            {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [2.0]}]},
            {"data": [{"index": 1, "embedding": [1.0]}, {"index": 2, "embedding": [2.0]}]},
            {"data": [{"embedding": [1.0]}, {"index": 1, "embedding": [2.0]}]},
            {"data": [{"index": "0", "embedding": [1.0]}, {"index": 1, "embedding": [2.0]}]},
            {"data": [{"index": True, "embedding": [1.0]}, {"index": 1, "embedding": [2.0]}]},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), patch(
                "backend.app.services.knowledge_embedding.urlopen",
                return_value=self._mock_response(payload),
            ):
                with self.assertRaises(KnowledgeEmbeddingError):
                    self.client.embed_documents(["first", "second"])

    def test_count_mismatch_is_rejected(self) -> None:
        payload = {"data": [{"index": 0, "embedding": [1.0]}]}
        with patch(
            "backend.app.services.knowledge_embedding.urlopen",
            return_value=self._mock_response(payload),
        ):
            with self.assertRaises(KnowledgeEmbeddingError):
                self.client.embed_documents(["first", "second"])


if __name__ == "__main__":
    unittest.main()
