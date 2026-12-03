"""批量上传接口的自动化测试：不依赖 MySQL，也不消耗真实 API Key。"""

import io
import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.security import get_current_user
from backend.app.services import documents_service
from backend.db.base import Base
from backend.db.models import TechnicalDocument, Role, User
from backend.db.session import get_db

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


def make_tmp_dir(name: str) -> Path:
    path = TMP_ROOT / f"{name}-{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


class BatchUploadApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = make_tmp_dir("batch")
        cls.upload_dir = cls._tmpdir / "upload"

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
            upload_path=cls.upload_dir,
            max_upload_size=1,
        )

        cls._original_get_settings = documents_service.get_settings
        documents_service.get_settings = lambda: cls._settings  # type: ignore[assignment]
        cls._original_factory_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]

        # patch 目标 = 实际 import 使用 .delay 的 documents 模块（见 §4 实现）
        cls._task_patcher = patch("backend.app.api.documents.ingest_document_task", create=True)
        cls.mock_ingest_task = cls._task_patcher.start()

        app = create_app()
        cls.app = app

        fake_admin = User(
            id="test-admin",
            username="admin",
            hashed_password="unused",
            role=Role.admin,
        )
        app.dependency_overrides[get_current_user] = lambda: fake_admin

        def override_get_db():
            with cls._session_factory() as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app, raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._task_patcher.stop()
        documents_service.get_settings = cls._original_get_settings
        factory.get_settings = cls._original_factory_get_settings  # type: ignore[assignment]
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self) -> None:
        from backend.app.rate_limit import limiter

        limiter.reset()
        with self._session_factory() as session:
            session.execute(delete(TechnicalDocument))
            session.commit()
        self.mock_ingest_task.reset_mock(side_effect=True)

    # 关键：字段名 files，多次 append 模拟多文件
    def _upload_batch(self, files: list[tuple[str, bytes]], **form: str):
        return self.client.post(
            "/api/documents/batch",
            files=[("files", (name, io.BytesIO(data), "text/plain")) for name, data in files],
            data=form,
        )

    def test_batch_upload_all_success(self) -> None:
        response = self._upload_batch(
            [("a.txt", b"doc-a"), ("b.txt", b"doc-b"), ("c.txt", b"doc-c")],
            topic="人才政策",
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["data"]
        self.assertEqual(body["total"], 3)
        self.assertEqual(body["succeeded"], 3)
        self.assertEqual(body["failed"], 0)
        for r in body["results"]:
            self.assertEqual(r["status"], "success")
            self.assertEqual(r["document"]["topic"], "人才政策")
        # 每个文件投一条任务
        self.assertEqual(self.mock_ingest_task.delay.call_count, 3)
        for r in body["results"]:
            self.mock_ingest_task.delay.assert_any_call(r["document"]["id"])

    def test_batch_partial_failure_isolates_bad_file(self) -> None:
        # b.exe 非法类型，只应影响它自己，其余两份照常成功
        response = self._upload_batch(
            [("good1.txt", b"g1"), ("bad.exe", b"binary"), ("good2.txt", b"g2")]
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["data"]
        self.assertEqual(body["total"], 3)
        self.assertEqual(body["succeeded"], 2)
        self.assertEqual(body["failed"], 1)
        statuses = {r["filename"]: r["status"] for r in body["results"]}
        self.assertEqual(statuses["good1.txt"], "success")
        self.assertEqual(statuses["bad.exe"], "failed")
        self.assertEqual(statuses["good2.txt"], "success")
        self.assertEqual(self.mock_ingest_task.delay.call_count, 2)

    def test_batch_duplicate_inside_batch(self) -> None:
        # 两份内容相同的文件：第一份成功，第二份判 duplicate
        response = self._upload_batch([("x.txt", b"same"), ("y.txt", b"same")])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["data"]
        self.assertEqual(body["succeeded"], 1)
        self.assertEqual(body["failed"], 1)
        by_name = {r["filename"]: r for r in body["results"]}
        self.assertEqual(by_name["x.txt"]["status"], "success")
        self.assertEqual(by_name["y.txt"]["status"], "duplicate")
        self.mock_ingest_task.delay.assert_called_once()

    def test_batch_broker_failure_marks_one_failed(self) -> None:
        # 模拟 broker 在投递第三份时挂掉：前两份 success，第三份 failed（文档已保存）
        count = {"n": 0}

        def fake_delay(document_id: str) -> None:
            count["n"] += 1
            if count["n"] == 3:
                raise ConnectionError("broker down")

        self.mock_ingest_task.delay.side_effect = fake_delay
        response = self._upload_batch([("1.txt", b"one"), ("2.txt", b"two"), ("3.txt", b"three")])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()["data"]
        self.assertEqual(body["succeeded"], 2)
        self.assertEqual(body["failed"], 1)
        results = {r["filename"]: r for r in body["results"]}
        self.assertEqual(results["1.txt"]["status"], "success")
        self.assertEqual(results["2.txt"]["status"], "success")
        self.assertEqual(results["3.txt"]["status"], "failed")
        self.assertIn("任务队列投递失败", results["3.txt"]["error"])
        with self._session_factory() as session:
            saved = session.get(TechnicalDocument, results["3.txt"]["document"]["id"])
            self.assertIsNotNone(saved)
            self.assertEqual(saved.status.value, "failed")

    def test_batch_rejects_too_many_files(self) -> None:
        files = [(f"f{i}.txt", b"x") for i in range(21)]
        response = self._upload_batch(files)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("最多上传", response.json()["message"])
        self.mock_ingest_task.delay.assert_not_called()

    def test_batch_requires_at_least_one_file(self) -> None:
        response = self.client.post("/api/documents/batch", data={"topic": "x"})
        self.assertEqual(response.status_code, 422, response.text)
        self.mock_ingest_task.delay.assert_not_called()


if __name__ == "__main__":
    unittest.main()
