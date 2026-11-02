"""
docs/05-删除链路修复与重新上传指南.md 的验收测试。

覆盖文档 §6 验收清单里可用自动化验证的条目：
- BUG①：删除后不再投递 ingest_document_task，文档状态不被改成 failed
- BUG③：软删除释放 content_hash（deleted:<id>），同一文件删除后可重传（200）
        未删除的同内容文件再传仍 409（去重没被改坏）
- 幂等：同一 id 连删两次，第二次 200
- MySQL 侧：deleted_at 写入、document_chunk 分块清空、磁盘文件删除
- BUG②：Milvus 清理失败不阻断删除，且调用过 delete_document_vectors

运行（项目根目录）：
    .venv\\Scripts\\python.exe -m unittest tests.test_delete_pipeline -v
或全量：
    .venv\\Scripts\\python.exe -m pytest -q

设计说明：
- 与 tests/test_documents_api.py 相同的套路：内存 SQLite + monkey patch get_settings
  + 鉴权桩（admin）+ TestClient。
- Milvus 用假 client 桩掉（不依赖真实 Milvus），同时可注入「清理失败」来验证
  best-effort 语义：删除接口必须仍然 200。
"""

import io
import os
import shutil
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.security import get_current_user
from backend.app.services import documents_service, pipeline, vector_store
from backend.db.base import Base
from backend.db.models import DocumentChunk, PolicyDocument, Role, User
from backend.db.session import get_db

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


class DeletePipelineTest(unittest.TestCase):
    """删除链路验收：对应 docs/05 §6 验收清单。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = TMP_ROOT / f"delete-{os.getpid()}"
        cls.upload_dir = cls._tmpdir / "upload"
        cls.upload_dir.mkdir(parents=True, exist_ok=True)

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
        cls._original_ds_get_settings = documents_service.get_settings
        documents_service.get_settings = lambda: cls._settings  # type: ignore[assignment]
        cls._original_factory_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]

        # ---- Milvus 假桩：记录删除调用，可注入失败 ----
        cls.milvus_delete_calls: list[str] = []
        cls.milvus_fail = False

        class _FakeMilvusClient:
            pass

        def _fake_get_milvus_client(uri: str):
            return _FakeMilvusClient()

        def _fake_delete_document_vectors(client, collection: str, document_id: str):
            cls.milvus_delete_calls.append(document_id)
            if cls.milvus_fail:
                raise RuntimeError("milvus down")

        cls._original_get_milvus_client = vector_store.get_milvus_client
        cls._original_delete_vectors = vector_store.delete_document_vectors
        vector_store.get_milvus_client = _fake_get_milvus_client  # type: ignore[assignment]
        vector_store.delete_document_vectors = _fake_delete_document_vectors  # type: ignore[assignment]

        # ---- Celery 假桩：记录 ingest_document_task 是否被投递（BUG① 验收）----
        cls.task_calls: list[str] = []

        class _FakeTask:
            @staticmethod
            def delay(document_id: str):
                cls.task_calls.append(document_id)

        cls._original_ingest_task = pipeline.ingest_document_task
        pipeline.ingest_document_task = _FakeTask  # type: ignore[assignment]
        # 说明：backend.app.api.documents 已不再导入 ingest_document_task（BUG① 从导入层面根除），
        # 若将来有人把误投代码加回来，此处恢复对 documents_api 的属性桩即可。

        app = create_app()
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
        # 收尾也重置限流器，避免本类的上传把 10/minute 配额留给后续测试类（429 污染）
        from backend.app.rate_limit import limiter

        limiter.reset()
        documents_service.get_settings = cls._original_ds_get_settings  # type: ignore[assignment]
        factory.get_settings = cls._original_factory_get_settings  # type: ignore[assignment]
        vector_store.get_milvus_client = cls._original_get_milvus_client
        vector_store.delete_document_vectors = cls._original_delete_vectors
        pipeline.ingest_document_task = cls._original_ingest_task  # type: ignore[assignment]
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self) -> None:
        # 每个用例前重置 slowapi 限流器，避免同进程连跑多用例撞上 10/minute 的 429
        from backend.app.rate_limit import limiter

        limiter.reset()
        with self._session_factory() as session:
            session.execute(delete(PolicyDocument))
            session.execute(delete(DocumentChunk))
            session.commit()
        self.milvus_delete_calls.clear()
        self.milvus_fail = False
        self.task_calls.clear()

    # ---------- 辅助 ----------

    def _upload(self, name: str, data: bytes = b"hello-delete"):
        return self.client.post(
            "/api/documents",
            files={"file": (name, io.BytesIO(data), "text/plain")},
        )

    def _doc(self, document_id: str) -> PolicyDocument | None:
        with self._session_factory() as session:
            return session.get(PolicyDocument, document_id)

    def _add_chunks(self, document_id: str, n: int = 2) -> None:
        with self._session_factory() as session:
            for i in range(n):
                session.add(
                    DocumentChunk(document_id=document_id, seq=i, content=f"chunk-{i}")
                )
            doc = session.get(PolicyDocument, document_id)
            if doc is not None:
                doc.chunk_count = n
            session.commit()

    # ---------- 验收清单逐条 ----------

    def test_1_delete_marks_deleted_at_and_releases_hash(self) -> None:
        """清单：deleted_at 有值 + content_hash = 'deleted:<id>'（BUG③ 的一半）。"""
        doc_id = self._upload("a.txt").json()["data"]["id"]
        resp = self.client.delete(f"/api/documents/{doc_id}")
        self.assertEqual(resp.status_code, 200, resp.text)

        doc = self._doc(doc_id)
        assert doc is not None
        self.assertIsNotNone(doc.deleted_at)
        self.assertEqual(doc.content_hash, f"deleted:{doc_id}")

    def test_2_delete_clears_chunks_and_file(self) -> None:
        """清单：document_chunk 分块清空 + 磁盘文件删除。"""
        doc_id = self._upload("b.txt").json()["data"]["id"]
        self._add_chunks(doc_id, n=3)
        doc = self._doc(doc_id)
        stored = Path(doc.stored_path)  # type: ignore[arg-type]
        self.assertTrue(stored.exists())

        self.client.delete(f"/api/documents/{doc_id}")

        with self._session_factory() as session:
            n = len(
                list(
                    session.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.document_id == doc_id
                        )
                    )
                )
            )
        self.assertEqual(n, 0)
        self.assertFalse(stored.exists())

    def test_3_delete_calls_milvus_with_document_id(self) -> None:
        """清单：删除时调用过 Milvus 向量清理（按 document_id）。"""
        doc_id = self._upload("c.txt").json()["data"]["id"]
        self.client.delete(f"/api/documents/{doc_id}")
        self.assertIn(doc_id, self.milvus_delete_calls)

    def test_4_milvus_failure_does_not_block_delete(self) -> None:
        """BUG② 验收：Milvus 清理抛异常，删除接口仍 200、deleted_at 仍写入。"""
        self.milvus_fail = True
        doc_id = self._upload("d.txt").json()["data"]["id"]
        resp = self.client.delete(f"/api/documents/{doc_id}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIsNotNone(self._doc(doc_id).deleted_at)

    def test_5_reupload_after_delete_returns_200(self) -> None:
        """BUG③ 核心验收：删除后同一份文件可重新上传（修复前 409）。"""
        first = self._upload("e.txt", data=b"same-bytes")
        self.assertEqual(first.status_code, 200, first.text)
        doc_id = first.json()["data"]["id"]

        deleted = self.client.delete(f"/api/documents/{doc_id}")
        self.assertEqual(deleted.status_code, 200, deleted.text)

        second = self._upload("e.txt", data=b"same-bytes")
        self.assertEqual(second.status_code, 200, second.text)
        new_id = second.json()["data"]["id"]
        self.assertNotEqual(new_id, doc_id)  # 新行、新 id
        self.assertIsNone(self._doc(new_id).deleted_at)

    def test_6_duplicate_upload_still_409_when_alive(self) -> None:
        """清单：未删除的相同内容再传仍 409（去重没被改坏）。"""
        first = self._upload("f.txt", data=b"alive-bytes")
        self.assertEqual(first.status_code, 200, first.text)
        second = self._upload("f2.txt", data=b"alive-bytes")
        self.assertEqual(second.status_code, 409, second.text)

    def test_7_delete_is_idempotent(self) -> None:
        """清单：同一 id 删两次，第二次 200（修复前 404）。"""
        doc_id = self._upload("g.txt").json()["data"]["id"]
        first = self.client.delete(f"/api/documents/{doc_id}")
        second = self.client.delete(f"/api/documents/{doc_id}")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)

    def test_8_delete_does_not_dispatch_ingest_task(self) -> None:
        """BUG① 验收：删除后不投递 ingest_document_task，状态不被改成 failed。"""
        doc_id = self._upload("h.txt").json()["data"]["id"]
        resp = self.client.delete(f"/api/documents/{doc_id}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self.task_calls, [])  # 修复前会有一条 document_id
        doc = self._doc(doc_id)
        assert doc is not None
        self.assertNotEqual(doc.status.value, "failed")

    def test_9_deleted_document_hidden_from_list_and_404_on_get(self) -> None:
        """清单：删除后列表不可见、单查 404。"""
        doc_id = self._upload("i.txt").json()["data"]["id"]
        self.client.delete(f"/api/documents/{doc_id}")
        listed = self.client.get("/api/documents").json()["data"]
        self.assertNotIn(doc_id, [item["id"] for item in listed])
        self.assertEqual(
            self.client.get(f"/api/documents/{doc_id}").status_code, 404
        )

    def test_10_delete_missing_returns_404(self) -> None:
        """边界：删除不存在的 id → 404。"""
        resp = self.client.delete("/api/documents/00000000-0000-0000-0000-000000000000")
        self.assertEqual(resp.status_code, 404, resp.text)


if __name__ == "__main__":
    unittest.main()
