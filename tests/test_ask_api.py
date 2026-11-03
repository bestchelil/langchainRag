"""RAG 问答接口自动化测试：mock 召回与生成，不依赖 Milvus/DeepSeek/真实 MySQL。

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
from backend.db.base import Base
from backend.db.models import DocumentStatus, PolicyDocument, Role, User
from backend.db.session import get_db

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


def make_tmp_dir(name: str) -> Path:
    path = TMP_ROOT / f"{name}-{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


# search_chunks 的返回形状（见 vector_store.py 的 search_chunks docstring）。
FAKE_HITS = [
    {
        "document_id": "doc-1",
        "seq": 0,
        "content": "高校毕业生落户需在本市就业并连续缴纳社保满 6 个月。",
        "score": 0.93,
    },
]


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

    def _seed_document(self, document_id: str = "doc-1") -> None:
        """往内存库塞一份文档，用来验证来源的 filename/topic 补全。"""
        with self._session_factory() as session:
            session.add(
                PolicyDocument(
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
    @patch("backend.app.services.qa_service.search_chunks", return_value=FAKE_HITS)
    @patch("backend.app.services.qa_service.invoke_text", new_callable=AsyncMock)
    def test_ask_returns_answer_and_sources(self, mock_invoke, _mock_search):
        mock_invoke.return_value = ("根据 [1] 的说明，需缴纳社保满 6 个月。", {})
        self._seed_document()

        resp = self.client.post("/api/ask", json={"question": "高校毕业生怎么落户？"})

        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual(data["answer"], "根据 [1] 的说明，需缴纳社保满 6 个月。")
        self.assertEqual(len(data["sources"]), 1)
        self.assertEqual(data["sources"][0]["document_id"], "doc-1")
        self.assertEqual(data["sources"][0]["filename"], "落户政策.txt")
        self.assertEqual(data["sources"][0]["topic"], "人才政策")
        self.assertAlmostEqual(data["sources"][0]["score"], 0.93)

    def test_ask_rejects_blank_question(self):
        resp = self.client.post("/api/ask", json={"question": "   "})
        self.assertEqual(resp.status_code, 422, resp.text)

    @patch("backend.app.services.qa_service.search_chunks", side_effect=RuntimeError("milvus down"))
    def test_ask_returns_502_on_retrieval_failure(self, _mock_search):
        resp = self.client.post("/api/ask", json={"question": "社保怎么交？"})
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertIn("向量检索失败", resp.json()["message"])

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
