"""
文档接口的自动化测试：不依赖 MySQL，也不消耗真实 API Key。
运行：python -m unittest discover -s tests -t . -v
"""

import io
import os
import re
import shutil
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers

from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.services import documents_service
from backend.db.base import Base
from backend.db.models import PolicyDocument
from backend.db.session import get_db

# 测试用的临时目录放在 tests/.tmp 下，避免依赖系统 %TEMP% 的权限策略。
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


# 创建临时目录
def make_tmp_dir(name: str) -> Path:
    path = (
        TMP_ROOT / f"{name}-{os.getpid()}"
    )  # 临时目录名加上进程 ID，避免不同进程之间冲突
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
            deepseek_api_key="test-key",
            database_url="sqlite://",
            upload_path=cls.upload_dir,
            max_upload_size=1,
        )
        # 测试中做 monkey patch（猴子补丁）时，先把原始函数引用保存下来
        cls._original_get_settings = documents_service.get_settings
        #  monkey patch 的第二步：替换。它把 documents_service.get_settings 换成一个假的、无参数的函数
        #  调用时返回 cls._settings
        documents_service.get_settings = lambda: cls._settings

        app = create_app()

        # 这里每次请求都会创建一个数据库会话   提供给app.dependency_overrides
        def override_get_db():
            with cls._session_factory() as session:
                yield session

        # 把 FastAPI 应用里原有的数据库依赖 get_db，临时替换成测试专用的 override_get_db
        app.dependency_overrides[get_db] = override_get_db
        # 测试连接
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        documents_service.get_settings = cls._original_get_settings
        # 归删除测试类创建的临时目录 cls._tmpdir
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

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
        self.assertEqual(body["filename"], "a.txt")
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["topic"], "人才政策")
        self.assertTrue(any(self.upload_dir.iterdir()))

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
        self.assertIn("exe", response.json()["detail"])

    def test_reject_no_extension(self) -> None:
        response = self._upload("noext")
        self.assertEqual(response.status_code, 400)
        self.assertIn("扩展名", response.json()["detail"])

    def test_reject_long_topic(self) -> None:
        response = self._upload("d.txt", topic="政" * 101)
        self.assertEqual(response.status_code, 400)
        self.assertIn("topic", response.json()["detail"])

    def test_empty_topic_becomes_none(self) -> None:
        response = self._upload("e.txt", topic="   ")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["topic"])

    def test_reject_oversize(self) -> None:
        response = self._upload("big.txt", data=b"a" * (1024 * 1024 + 1))
        self.assertEqual(response.status_code, 413, response.text)

    # 测试文档列表接口的默认行为与分页参数校验的方法。
    # 整体在验证三件事：正常分页能工作、limit 越界返回 422、offset 为负返回 422。
    def test_list_defaults_and_pagination(self) -> None:
        self._upload("f.txt")
        response = self.client.get("/api/documents", params={"limit": 1})
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.json()), 1)

        self.assertEqual(
            self.client.get("/api/documents", params={"limit": 0}).status_code, 422
        )
        self.assertEqual(
            self.client.get("/api/documents", params={"limit": 201}).status_code, 422
        )
        self.assertEqual(
            self.client.get("/api/documents", params={"offset": -1}).status_code, 422
        )


class SaveUploadCleanupTest(unittest.TestCase):
    """文件写入后若数据库操作失败，落盘文件必须被删除。"""

    class _FailingSession:
        def __init__(self, error: Exception) -> None:
            self.error = error
            self.rolled_back = False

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
            deepseek_api_key="test-key",
            database_url="sqlite://",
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
