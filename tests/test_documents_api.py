"""
文档接口的自动化测试：不依赖 MySQL，也不消耗真实 API Key。
运行：python -m unittest discover -s tests -t . -v
"""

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
from starlette.datastructures import Headers

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.security import get_current_user
from backend.app.services import documents_service
from backend.db.base import Base
from backend.db.models import TechnicalDocument, Role, User
from backend.db.session import get_db

# 测试用的临时目录放在 tests/.tmp 下，避免依赖系统 %TEMP% 的权限策略。
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


# 创建临时目录
def make_tmp_dir(name: str) -> Path:
    path = TMP_ROOT / f"{name}-{os.getpid()}"  # 临时目录名加上进程 ID，避免不同进程之间冲突
    path.mkdir(parents=True, exist_ok=True)
    return path


"""
unittest.TestCase 是 Python 标准库 unittest 中测试用例的基类。
通过继承它来编写测试类，框架会自动发现并运行其中以 test_ 开头的方法。
"""


class DocumentsApiTest(unittest.TestCase):
    # 类方法，在所有测试用例运行之前执行
    @classmethod
    # 为整个测试类创建一个临时工作目录，并在其中准备一个上传目录。
    def setUpClass(cls) -> None:
        cls._tmpdir = make_tmp_dir("api")
        cls.upload_dir = cls._tmpdir / "upload"

        # 内存 SQLite + StaticPool：
        engine = create_engine(
            "sqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=engine)
        # Sql 的会话工厂
        cls._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

        cls._settings = Settings(
            _env_file=None,
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            upload_path=cls.upload_dir,
            max_upload_size=1,
        )
        # 测试中做 monkey patch（猴子补丁）时，先把原始函数引用保存下来
        cls._original_get_settings = documents_service.get_settings
        #  monkey patch 的第二步：替换。它把 documents_service.get_settings 换成一个假的、无参数的函数  # noqa: E501
        #  调用时返回 cls._settings
        documents_service.get_settings = lambda: cls._settings  # type: ignore[assignment]

        # create_app() 内部会读 config.get_settings()，这里同样换成测试配置，
        # 保证测试不依赖 backend/.env（CI 里没有该文件也能跑）。
        cls._original_factory_get_settings = factory.get_settings
        factory.get_settings = lambda: cls._settings  # type: ignore[assignment]

        # patch 必须指向实际使用 .delay 的 documents 模块，而不是 pipeline 模块。
        # create=True 让“先写测试”阶段也能运行：当前 documents 尚未导入该任务。
        cls._task_patcher = patch("backend.app.api.documents.ingest_document_task", create=True)
        cls.mock_ingest_task = cls._task_patcher.start()

        app = create_app()
        cls.app = app

        # 鉴权桩：让所有请求都以 admin 身份通过，避免每个用例都发 JWT。
        fake_admin = User(
            id="test-admin",
            username="admin",
            hashed_password="unused",
            role=Role.admin,
        )
        app.dependency_overrides[get_current_user] = lambda: fake_admin

        # 这里每次请求都会创建一个数据库会话   提供给app.dependency_overrides
        def override_get_db():
            with cls._session_factory() as session:
                yield session

        # 把 FastAPI 应用里原有的数据库依赖 get_db，临时替换成测试专用的 override_get_db
        app.dependency_overrides[get_db] = override_get_db
        # 测试连接
        # raise_server_exceptions=False：500 错误走全局异常处理器返回 envelope，
        # 而不是让 TestClient 把异常重新抛出。
        cls.client = TestClient(app, raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._task_patcher.stop()
        documents_service.get_settings = cls._original_get_settings
        factory.get_settings = cls._original_factory_get_settings  # type: ignore[assignment]
        # 归删除测试类创建的临时目录 cls._tmpdir
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self) -> None:
        # 同一 TestClient 地址共享限流器计数；逐例复位，防止多次上传误报 429。
        from backend.app.rate_limit import limiter

        limiter.reset()
        # 每个用例前清空文档表，避免 content_hash 去重把不同用例的相同内容判成重复
        with self._session_factory() as session:
            session.execute(delete(TechnicalDocument))
            session.commit()

        # 避免其它测试的调用次数 / 模拟异常影响当前用例。
        self.mock_ingest_task.reset_mock(side_effect=True)

    # 上传测试
    def _upload(self, name: str, data: bytes = b"hello", **form: str):
        return self.client.post(
            "/api/documents",
            files={"file": (name, io.BytesIO(data), "text/plain")},
            data=form,
        )

    def test_upload_ok(self) -> None:
        response = self._upload("a.txt", topic="人才政策")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["message"], "success")
        data = body["data"]
        self.assertEqual(data["filename"], "a.txt")
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["topic"], "人才政策")

    def test_upload_dispatches_exactly_once(self) -> None:
        response = self._upload("queued.txt", data=b"fresh-document")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["status"], "pending")
        self.mock_ingest_task.delay.assert_called_once_with(data["id"])
        with self._session_factory() as session:
            saved = session.get(TechnicalDocument, data["id"])
            self.assertIsNotNone(saved)
            self.assertIsNone(saved.deleted_at)

    def test_invalid_upload_does_not_dispatch(self) -> None:
        response = self._upload("blocked.exe", data=b"binary")
        self.assertEqual(response.status_code, 400, response.text)
        self.mock_ingest_task.delay.assert_not_called()

    def test_duplicate_upload_does_not_dispatch_twice(self) -> None:
        first = self._upload("first.txt", data=b"same-upload-bytes")
        self.assertEqual(first.status_code, 200, first.text)
        first_id = first.json()["data"]["id"]
        second = self._upload("again.txt", data=b"same-upload-bytes")
        self.assertEqual(second.status_code, 409, second.text)
        self.mock_ingest_task.delay.assert_called_once_with(first_id)

    def test_doc_binary_is_rejected_before_dispatch(self) -> None:
        response = self._upload("unsupported.doc", data=b"legacy-doc")
        self.assertEqual(response.status_code, 400)
        self.mock_ingest_task.delay.assert_not_called()

    def test_busy_document_delete_returns_conflict(self) -> None:
        from backend.app.services.processor import DocumentBusyError

        with patch(
            "backend.app.api.documents.soft_delete", side_effect=DocumentBusyError("secret-path")
        ):
            response = self.client.delete("/api/documents/busy")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["message"], "DOCUMENT_BUSY")
        self.assertNotIn("secret-path", response.text)

    def test_broker_failure_marks_saved_document_failed(self) -> None:
        self.mock_ingest_task.delay.side_effect = ConnectionError("broker down")
        response = self._upload("broker-fail.txt", data=b"new-bytes-for-broker")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["status"], "failed")
        self.assertIn("文档处理失败", data["error_message"])
        self.assertNotIn("broker down", response.text)
        self.mock_ingest_task.delay.assert_called_once_with(data["id"])
        with self._session_factory() as session:
            saved = session.get(TechnicalDocument, data["id"])
            self.assertIsNotNone(saved)
            self.assertEqual(saved.status.value, "failed")
            self.assertIsNone(saved.deleted_at)

    def test_upload_accepts_trailing_slash(self) -> None:
        response = self.client.post(
            "/api/documents/",
            files={"file": ("b.txt", io.BytesIO(b"x"), "text/plain")},
        )
        # 断言“服务器返回的 HTTP 状态码等于 200”；如果不等于，把响应正文一起打出来当错误说明。
        self.assertEqual(response.status_code, 200, response.text)

    # 测试的是：上传一个 .exe 文件时，接口应该拒绝并返回 400，错误信息里要提到 exe。
    def test_reject_extension(self) -> None:
        response = self._upload("c.exe")
        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertEqual(body["code"], 400)
        self.assertIsNone(body["data"])
        self.assertIn("exe", body["message"])

    def test_reject_no_extension(self) -> None:
        response = self._upload("noext")
        self.assertEqual(response.status_code, 400)
        self.assertIn("扩展名", response.json()["message"])

    def test_reject_long_topic(self) -> None:
        response = self._upload("d.txt", topic="政" * 101)
        self.assertEqual(response.status_code, 400)
        self.assertIn("topic", response.json()["message"])

    def test_empty_topic_becomes_none(self) -> None:
        response = self._upload("e.txt", topic="   ")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["data"]["topic"])

    def test_reject_oversize(self) -> None:
        response = self._upload("big.txt", data=b"a" * (1024 * 1024 + 1))
        self.assertEqual(response.status_code, 413, response.text)

    # 测试文档列表接口的默认行为与分页参数校验的方法。
    # 整体在验证三件事：正常分页能工作、limit 越界返回 422、offset 为负返回 422。
    def test_list_defaults_and_pagination(self) -> None:
        self._upload("f.txt")
        response = self.client.get("/api/documents", params={"limit": 1})
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.json()["data"]), 1)

        self.assertEqual(self.client.get("/api/documents", params={"limit": 0}).status_code, 422)
        self.assertEqual(self.client.get("/api/documents", params={"limit": 201}).status_code, 422)
        self.assertEqual(self.client.get("/api/documents", params={"offset": -1}).status_code, 422)

    def test_response_has_request_id_header(self) -> None:
        response = self._upload("rid.txt")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers.get("X-Request-ID"))

        response2 = self.client.post(
            "/api/documents",
            files={"file": ("rid2.txt", io.BytesIO(b"x"), "text/plain")},
            headers={"X-Request-ID": "my-custom-id"},
        )
        self.assertEqual(response2.headers.get("X-Request-ID"), "my-custom-id")

    def test_unhandled_error_returns_envelope(self) -> None:
        def broken_get_db():
            raise RuntimeError("boom")

        # 临时换成会抛错的 get_db，测完再恢复原来的 override，避免后续用例误用真实 get_db。
        previous = self.app.dependency_overrides.get(get_db)
        self.app.dependency_overrides[get_db] = broken_get_db
        try:
            response = self.client.get("/api/documents")
        finally:
            if previous is None:
                self.app.dependency_overrides.pop(get_db, None)
            else:
                self.app.dependency_overrides[get_db] = previous
        self.assertEqual(response.status_code, 500)
        body = response.json()
        self.assertEqual(body["code"], 500)
        self.assertIsNone(body["data"])


class SaveUploadCleanupTest(unittest.TestCase):
    """文件写入后若数据库操作失败，落盘文件必须被删除。"""

    class _FailingSession:
        def __init__(self, error: Exception) -> None:
            self.error = error
            self.rolled_back = False

        def scalar(self, _stmt) -> None:
            return None  # 去重检查：库里没有相同哈希

        def add(self, _obj) -> None:
            pass

        def commit(self) -> None:
            raise self.error

        def refresh(self, _obj) -> None:
            raise self.error

        def rollback(self) -> None:
            self.rolled_back = True

    def test_file_removed_on_unexpected_error(self) -> None:
        from fastapi import UploadFile

        tmp = make_tmp_dir("cleanup")
        upload_dir = tmp / "upload"
        settings = Settings(
            _env_file=None,
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
            upload_path=upload_dir,
        )
        original = documents_service.get_settings
        #  documents_service.get_settings 换成一个假的、无参数的函数
        documents_service.get_settings = lambda: settings  # type: ignore[assignment]

        try:
            session = self._FailingSession(RuntimeError("boom"))
            upload = UploadFile(
                file=io.BytesIO(b"hello"),
                filename="a.txt",
                headers=Headers({"content-type": "text/plain"}),
            )
            with self.assertRaises(RuntimeError):
                documents_service.save_upload(session, upload, None, None)  # type: ignore[arg-type]
            self.assertTrue(session.rolled_back)
            self.assertEqual(list(upload_dir.glob("*")), [])
        finally:
            # 恢复原来的 documents_service.get_settings
            documents_service.get_settings = original  # type: ignore[assignment]
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
