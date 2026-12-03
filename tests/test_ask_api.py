"""知识库检索接口测试：mock 召回，不依赖 Milvus/LLM/真实 MySQL。

运行：.venv/Scripts/python.exe -m pytest tests/test_ask_api.py -q
"""

import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.security import get_current_user
from backend.app.services import qa_service
from backend.app.services.retrieval_service import ParentBlock, RetrievalResult
from backend.db.base import Base
from backend.db.models import DocumentStatus, TechnicalDocument, Role, User
from backend.db.session import get_db

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


def make_tmp_dir(name: str) -> Path:
    path = TMP_ROOT / f"{name}-{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


# hybrid_retrieve 的返回形状（见 retrieval_service.RetrievalResult）。
FAKE_RESULT = RetrievalResult(
    sources=[
        {
            "document_id": "doc-1",
            "seq": 0,
            "parent_seq": 0,
            "content": "高校毕业生落户需在本市就业并连续缴纳社保满 6 个月。",
            "dense_score": 0.93,
            "dense_rank": 1,
            "sparse_score": 8.2,
            "sparse_rank": 2,
            "rrf_score": 0.0324,
            "rank": 1,
        },
    ],
    context_blocks=[
        ParentBlock(
            "p1",
            "doc-1",
            0,
            "高校毕业生落户政策全文……",
            False,
            "落户政策.txt",
            "人才政策",
            [0],
        ),
    ],
    context_chars=120,
    budget_chars=4000,
)


class AskApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = make_tmp_dir("ask")

        # 内存 SQLite + StaticPool（单连接共享，保证 seed 与请求看到同一份数据）。
        engine = create_engine(
            "sqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=engine)
        cls._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

        cls._settings = Settings(
            _env_file=None,
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            upload_path=cls._tmpdir / "upload",
        )

        # create_app() 内部读 factory.get_settings；ask_question() 内部读 qa_service.get_settings。
        # 两处都换成测试配置，保证不依赖 backend/.env。
        cls._original_factory_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]
        cls._original_qa_get_settings = qa_service.get_settings
        qa_service.get_settings = lambda: cls._settings  # type: ignore[assignment]

        app = create_app()
        cls.app = app

        # 鉴权桩：所有请求以 viewer 身份通过（viewer 是「只读」角色，足以提问）。
        fake_user = User(
            id="ask-user",
            username="asker",
            hashed_password="unused",
            role=Role.viewer,
        )
        app.dependency_overrides[get_current_user] = lambda: fake_user

        def override_get_db():
            with cls._session_factory() as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app, raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls) -> None:
        factory.get_settings = cls._original_factory_get_settings  # type: ignore[assignment]
        qa_service.get_settings = cls._original_qa_get_settings  # type: ignore[assignment]
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self) -> None:
        from backend.app.rate_limit import limiter

        limiter.reset()
        # 任何遗漏的真实模型/HTTP 调用都使测试失败，不允许假 key 外发。
        guard = patch("httpx.AsyncClient.send", side_effect=AssertionError("network forbidden"))
        self.network_guard = guard.start()
        self.addCleanup(guard.stop)

    def _seed_document(self, document_id: str = "doc-1") -> None:
        """往内存库塞一份文档，用来验证来源的 filename/topic 补全。"""
        with self._session_factory() as session:
            session.add(
                TechnicalDocument(
                    id=document_id,
                    filename="落户政策.txt",
                    stored_path="unused",
                    content_type="text/plain",
                    topic="人才政策",
                    content_hash=f"hash-{document_id}",
                    status=DocumentStatus.ready,
                )
            )
            session.commit()

    # 注意装饰器自下而上生效：最下面的 patch 是第一个入参。
    @patch("backend.app.services.qa_service.hybrid_retrieve", return_value=FAKE_RESULT)
    def test_ask_returns_generated_answer_and_sources(self, mock_retrieve):
        with (
            patch("backend.app.services.qa_service.create_model") as mock_create_model,
            patch(
                "backend.app.services.qa_service.invoke_text", new_callable=AsyncMock
            ) as mock_invoke,
        ):
            mock_invoke.return_value = ("需连续缴纳社保满6个月。【落户政策.txt】", None)
            self._seed_document()
            resp = self.client.post("/api/ask", json={"question": "高校毕业生怎么落户？"})

        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual(data["status"], "generated")
        self.assertIsNone(data["error_code"])
        self.assertIn("社保满6个月", data["answer"])
        self.assertEqual(len(data["sources"]), 1)
        self.assertEqual(data["sources"][0]["document_id"], "doc-1")
        self.assertEqual(data["sources"][0]["filename"], "落户政策.txt")
        self.assertEqual(data["sources"][0]["topic"], "人才政策")
        self.assertAlmostEqual(data["sources"][0]["dense_score"], 0.93)
        self.assertAlmostEqual(data["sources"][0]["rrf_score"], 0.0324)
        # 上下文面板：父块展开 + 预算
        self.assertEqual(len(data["context_blocks"]), 1)
        self.assertEqual(data["context_blocks"][0]["filename"], "落户政策.txt")
        self.assertEqual(data["context_chars"], 120)
        self.assertEqual(data["budget_chars"], 4000)
        mock_retrieve.assert_called_once()
        mock_create_model.assert_called_once()
        mock_invoke.assert_awaited_once()
        self.network_guard.assert_not_called()

    def test_ask_rejects_blank_question(self):
        resp = self.client.post("/api/ask", json={"question": "   "})
        self.assertEqual(resp.status_code, 422, resp.text)

    @patch(
        "backend.app.services.qa_service.hybrid_retrieve", side_effect=RuntimeError("milvus down")
    )
    def test_ask_returns_502_on_retrieval_failure(self, _mock_retrieve):
        resp = self.client.post("/api/ask", json={"question": "社保怎么交？"})
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertEqual(resp.json()["message"], "RETRIEVAL_FAILED")
        self.assertNotIn("milvus down", resp.text)

    @patch("backend.app.services.qa_service.hybrid_retrieve", return_value=FAKE_RESULT)
    def test_generation_failure_is_explicit_and_safe(self, _mock_retrieve):
        with (
            patch("backend.app.services.qa_service.create_model"),
            patch(
                "backend.app.services.qa_service.invoke_text",
                new_callable=AsyncMock,
                side_effect=RuntimeError("secret-key https://private.endpoint credentials"),
            ),
        ):
            resp = self.client.post("/api/ask", json={"question": "社保？"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["status"], "retrieval_only")
        self.assertEqual(data["error_code"], "GENERATION_FAILED")
        self.assertEqual(len(data["sources"]), 1)
        self.assertNotIn("secret-key", resp.text)
        self.assertNotIn("private.endpoint", resp.text)
        self.network_guard.assert_not_called()

    def test_prompt_role_is_neutral_and_configurable(self):
        prompt = qa_service.build_qa_prompt("问题", "片段")
        self.assertIn("技术文档问答助手", prompt)
        self.assertNotIn("政务", prompt)
        self.assertIn(
            "技术手册助手", qa_service.build_qa_prompt("Q", "C", assistant_role="技术手册助手")
        )

    def test_ask_requires_auth(self):
        # 临时摘掉鉴权桩，无 token 应返回 401；测完恢复。
        override = self.app.dependency_overrides.pop(get_current_user, None)
        try:
            resp = self.client.post("/api/ask", json={"question": "社保怎么交？"})
        finally:
            if override is not None:
                self.app.dependency_overrides[get_current_user] = override
        self.assertEqual(resp.status_code, 401, resp.text)


if __name__ == "__main__":
    unittest.main()
