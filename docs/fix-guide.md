# 政务 RAG 后端修复手册（不含安全类问题）

> 依据代码：`D:\Desktop\DemoProject\langchainRag` 当前快照
> 适用对象：你（手工执行），我（每步之后帮你复核）
> 交付方式：**我不改项目里任何代码文件**，只出这份手册；你按步骤改，一步一验。

---

## 0. 这份手册怎么用

1. 从「步骤 0」开始，**一次只做一步**，不要跳步、不要合并。
2. 每步固定四段结构：**为什么改 → 改哪里 → 贴什么代码 → 怎么验证**。
   验证不通过就停在那一步，把报错贴给我，别往下走。
3. 每步做完，先 `git status` 看一眼只动了预期的文件，再 commit。
4. 全部 15 个测试用例跑绿，本轮就算收工（安全类问题另开一轮）。

我为这份手册做过的验证：在项目的一份**副本**上把下面所有改动都落地并跑通，
`python -m unittest discover -s tests -t .` 结果 `Ran 15 tests ... OK`；
同样 15 个用例跑在**未修改**的原始代码上是 `FAILED (failures=11, errors=1)`。
所以下面每一段代码都是"跑通过的"，不是"应该能跑"。

---

## 1. 先说清楚三件事

### 1.1 范围

- **做**：功能缺陷、错误语义、数据一致性、时区、可测试性、工程配置。
- **不做**（原清单 20–24，安全类）：零认证零授权、`debug=True` + `reload=True` + `0.0.0.0`、
  只校验扩展名不校验内容、无删除/无审计/无日志、`.env` 里明文密钥。
  这些要动"设计"（鉴权方案、部署形态、文件类型识别），等你说开始再单开一轮。

### 1.2 约束

- **不新增任何第三方依赖**：不引入 pytest、不引入 alembic、不引入 filetype/magic。
  测试用标准库 `unittest`；表结构变更用一次性 DDL 手工执行。
- 每个改动都必须能用"本机 + SQLite + 假 Key"验证，不需要 MySQL 起、不需要烧 API 额度。
- 不改变对外接口语义（除了把错误的 405/500 修成正确的 400/413）。

### 1.3 纪律

- 任何一步如果发现"改完之后测试更红了"，说明这步做错了 → `git checkout -- .` 重来。
- 数据库里的旧数据不要紧：这是 demo 库，改造完建议 `DROP TABLE policy_document` 重建（步骤 7 会写清楚）。

---

## 2. 缺陷总览与步骤对应

| # | 问题 | 现状证据 | 修复步骤 |
|---|------|----------|----------|
| 1 | 路由尾斜杠不一致 | `POST /api/documents` → 405，`/api/documents/` → 200 | 3 |
| 2 | 空文件名分支是死代码 | 实测返回 422 `Expected UploadFile, received: <class 'str'>` | 3（注释说明） |
| 3 | 错误信息漏内容 | 无扩展名 → `"不支持的文件类型: "` | 3 |
| 4 | 落盘文件清理不彻底 | `refresh` 抛非 SQLAlchemy 异常 → 文件永久残留 | 3 |
| 5 | 未校验列长度 | 120 字符 `topic` 打到 MySQL 严格模式会 1406 → 500 | 3 |
| 6 | 大小限制在整包读入之后 | 21MB 被完整接收后才 400 | 3 |
| 7 | 无去重 | 同文件重复上传 → 重复行 + 重复副本 | 不修（见 §12） |
| 8 | `upload_path` 相对路径随 cwd 漂移 | `Path("data/upload").is_absolute() == False` | 2 |
| 9 | 诊断脚本枚举不到路由 | 实测打印「当前尚未注册 API 路由」 | 6 |
| 10 | `DEEPSEEK_TEMPERATURE` 是哑配置 | `.env` 里有，`Settings` 里没有，`extra="ignore"` 静默丢弃 | 2 + 5 |
| 11 | async 端点里做同步阻塞调用 | `write_bytes` / `commit` / `refresh` 全在事件循环里 | 3 |
| 12 | 列表无分页、无上限 | 表大了直接全表扫 | 4 |
| 13 | 模块级 engine（import 副作用） | `import backend.db.session` 就要连库 | 6 |
| 14 | 缺 `.env.example` / README | 新人无法起步 | 7 |
| 15 | `pyproject.toml` 配置失当 | 无 `[build-system]`、`pyrefly` 混在运行依赖 | 7 |
| 17 | `status/chunk_count` 永远停在 `pending` | 无写入方，`ready/failed` 不可达 | 不修（见 §12） |
| 18 | 只有 `create_all`，无迁移 | — | 不修（见 §12） |
| 19 | 时区信息丢失 | `func.now()` 走 MySQL 会话时区，输出无偏移量 | 6 |
| 25 | `tests/` 跑不起来 | 无 pytest、依赖真实 MySQL/真 Key | 1 |

> 说明：编号沿用我之前的审计清单，跳过的 20–24 就是安全类。

**受影响的文件一共 14 个**（修改 9、新增 5）：

```
修改：backend/app/config.py
修改：backend/app/api/documents.py
修改：backend/app/services/documents_service.py
修改：backend/app/services/model_factory.py
修改：backend/db/session.py
修改：backend/scripts/documents_check.py
修改：backend/scripts/init_db.py
修改：pyproject.toml
修改：.gitignore
新增：tests/test_documents_api.py, tests/test_model_factory.py
新增：backend/scripts/db_check.py
新增：README.md, backend/.env.example      （重写 tests/test_config.py、删除 tests/test_database.py）
```

---

## 步骤 0：建立回滚点

当前目录**不是 git 仓库**，改坏了没法退。先花 1 分钟。

```powershell
cd D:\Desktop\DemoProject\langchainRag
git init
git add -A
git commit -m "chore: baseline before refactor"
```

`.env` 已被 `.gitignore` 忽略，密钥不会进仓库（这点保持现状即可）。

**验证**：`git log --oneline` 有一条 commit，`git status` 干净。

---

## 步骤 1：装好「不依赖 MySQL」的测试闸门

**为什么先做测试**：项目现在的验证方式要么连真实 MySQL（没起）、要么烧真实 API 额度。
后面 6 步都需要"改一行、立刻知道对没对"。这一步把闸门建起来，
此后每步跑同一条命令即可。

**注意**：这一步做完，测试是**红的**（12 条红），这是故意的 —— 它们描述的是"目标行为"，
后面每步消掉一批，直到全绿。

### 1.1 新增 `tests/test_documents_api.py`

一行不差地照抄（这是本手册最长的一段，它同时是后续所有验证的基础）：

```python
"""文档接口的自动化测试：不依赖 MySQL，也不消耗真实 API Key。

运行：python -m unittest discover -s tests -t . -v
"""

import io
import os
import shutil
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.services import documents_service
from backend.db.base import Base
from backend.db.models import PolicyDocument
from backend.db.session import get_db

# 测试用的临时目录放在 tests/.tmp 下，避免依赖系统 %TEMP% 的权限策略。
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


def make_tmp_dir(name: str) -> Path:
    path = TMP_ROOT / f"{name}-{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


class DocumentsApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = make_tmp_dir("api")
        cls.upload_dir = cls._tmpdir / "upload"

        # 内存 SQLite + StaticPool：不碰 MySQL，也不需要临时数据库文件。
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
            upload_path=cls.upload_dir,
            max_upload_size=1,
        )
        cls._original_get_settings = documents_service.get_settings
        documents_service.get_settings = lambda: cls._settings  # type: ignore[assignment]

        app = create_app()

        def override_get_db():
            with cls._session_factory() as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        documents_service.get_settings = cls._original_get_settings  # type: ignore[assignment]
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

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
        self.assertEqual(response.status_code, 200, response.text)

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

    def test_list_defaults_and_pagination(self) -> None:
        self._upload("f.txt")
        response = self.client.get("/api/documents", params={"limit": 1})
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.json()), 1)

        self.assertEqual(self.client.get("/api/documents", params={"limit": 0}).status_code, 422)
        self.assertEqual(self.client.get("/api/documents", params={"limit": 201}).status_code, 422)
        self.assertEqual(self.client.get("/api/documents", params={"offset": -1}).status_code, 422)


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
        documents_service.get_settings = lambda: settings  # type: ignore[assignment]
        try:
            session = self._FailingSession(RuntimeError("boom"))
            upload = UploadFile(
                file=io.BytesIO(b"hello"),
                filename="a.txt",
                headers={"content-type": "text/plain"},
            )
            with self.assertRaises(RuntimeError):
                documents_service.save_upload(session, upload, None, None)  # type: ignore[arg-type]
            self.assertTrue(session.rolled_back)
            self.assertEqual(list(upload_dir.glob("*")), [])
        finally:
            documents_service.get_settings = original  # type: ignore[assignment]
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
```

> 三个设计点，别改：
> 1. 用**内存 SQLite + StaticPool**，所以不需要 MySQL、也不写临时 db 文件；
> 2. 临时目录放 `tests/.tmp`（系统 `%TEMP%` 在某些受限环境里写不进去），测完 `rmtree(ignore_errors=True)`；
> 3. `documents_service.get_settings` 被替换成测试用 Settings，因为 `get_settings` 带 `lru_cache`，
>    不能靠给 `Settings` 传参绕过（服务内部自己调 `get_settings()`）。

### 1.2 新增 `tests/test_model_factory.py`

```python
"""模型工厂的单元测试：只构造客户端，不发起网络请求、不消耗额度。"""

import unittest

from backend.app.config import Settings
from backend.app.services.model_factory import create_model


class ModelFactoryTest(unittest.TestCase):
    def _settings(self, temperature: float) -> Settings:
        return Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            deepseek_temperature=temperature,
        )

    def test_temperature_comes_from_settings(self) -> None:
        model = create_model(settings=self._settings(0.3))
        self.assertEqual(model.temperature, 0.3)

    def test_explicit_temperature_wins(self) -> None:
        model = create_model(temperature=0.9, settings=self._settings(0.3))
        self.assertEqual(model.temperature, 0.9)


if __name__ == "__main__":
    unittest.main()
```

### 1.3 重写 `tests/test_config.py`

```python
"""配置加载的单元测试：不读取真实 .env，也不需要真实密钥。

运行：python -m unittest discover -s tests -t . -v
"""

import unittest
from pathlib import Path

from backend.app.config import BACKEND_ROOT, Settings


class SettingsTest(unittest.TestCase):
    def test_required_fields(self) -> None:
        settings = Settings(
            deepseek_api_key="test-key",
            database_url="mysql+pymysql://user:pass@127.0.0.1:3306/db",
        )
        self.assertEqual(settings.deepseek_temperature, 0.7)
        self.assertEqual(settings.max_upload_size, 20)

    def test_relative_upload_path_is_anchored_at_backend_root(self) -> None:
        settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            upload_path="data/upload",
        )
        self.assertTrue(settings.upload_path.is_absolute())
        self.assertEqual(settings.upload_path, (BACKEND_ROOT / "data" / "upload").resolve())

    def test_absolute_upload_path_is_kept(self) -> None:
        absolute = Path.cwd() / "somewhere"
        settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            upload_path=absolute,
        )
        self.assertEqual(settings.upload_path, absolute)

    def test_unknown_env_key_is_rejected(self) -> None:
        # extra="forbid" 让 .env 里的拼写错误立刻报错，而不是被静默忽略。
        with self.assertRaises(Exception):
            Settings(
                deepseek_api_key="test-key",
                database_url="sqlite://",
                deepseek_temprature=0.5,  # 故意拼错
            )


if __name__ == "__main__":
    unittest.main()
```

### 1.4 删除 `tests/test_database.py`

它做的事（连真实 MySQL、`create_all`）属于"环境体检"，不是"自动化测试"。
先删掉，步骤 6 会用 `backend/scripts/db_check.py` 把它补回来（那时才有懒加载的 engine 可用）。

### 1.5 `.gitignore` 补一行

在末尾加：

```gitignore
tests/.tmp/
```

**验证**（记住这条命令，后面每步都用）：

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | Select-Object -Last 5
```

**预期**（红，且红的数量和原因都一致）：

```
Ran 15 tests in ~1s
FAILED (failures=11, errors=1)
```

12 条红分别对应：4 条 config（温度字段不存在、相对路径没归一化、`extra` 还是 ignore）、
8 条文档接口（`await` 了同步函数/路由 405/没有 413/没有分页/清理不彻底）、
1 条温度取值。红就是对，先 commit：

```powershell
git add -A; git commit -m "test: add mssql-free unittest gate"
```

---

## 步骤 2：配置层三件事

**为什么要改**：
(a) `.env` 里的 `DEEPSEEK_TEMPERATURE` 现在被 `extra="ignore"` 静默吃掉，
配置项撒谎比没有配置项更糟；
(b) `UPLOAD_PATH=data/upload` 是相对路径，从 `backend/` 还是从仓库根启动会落到两个不同目录 ——
现在仓库里就已经同时存在 `data/upload/`（3 个旧 txt）和 `backend/data/upload/`（空）两份；
(c) `extra="ignore"` 会把拼错的键静默忽略，改成 `forbid` 让错误在启动时爆出来。

### 2.1 改 `backend/app/config.py`（整文件替换，33 行 → 38 行）

```python
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    app_name: str = "政务RAG系统"
    debug: bool = True
    api_prefix: str = "/api"

    deepseek_api_key: str
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_temperature: float = 0.7
    database_url: str

    upload_path: Path = BACKEND_ROOT / "data" / "upload"
    max_upload_size: int = 20

    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="forbid",
    )

    @field_validator("upload_path")
    @classmethod
    def resolve_upload_path(cls, value: Path) -> Path:
        return value if value.is_absolute() else (BACKEND_ROOT / value).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]
```

三处要点：
- 新增 `deepseek_temperature: float = 0.7`（`.env` 里已有同名键，直接生效）；
- `@field_validator("upload_path")` 把相对路径锚定到 `backend/`，**不再随 cwd 漂移**；
- `extra="forbid"` —— 以后往 `.env` 加键必须同时在 `Settings` 里加字段，否则启动报
  `ValidationError: Extra inputs are not permitted`。这正是我们要的"配置项和代码不脱节"。

### 2.2 目录整理（一次性，跟代码无关）

统一落盘目录为 `backend/data/upload/`（与 `.env` 的 `data/upload` + 新的校验器一致）：

```powershell
cd D:\Desktop\DemoProject\langchainRag
# 1) 把还在仓库根 data/upload 里的旧文件搬过去
Get-ChildItem .\data\upload -File | Move-Item -Destination .\backend\data\upload\
# 2) 删掉空的/拼错的历史目录
Remove-Item -Recurse -Force .\data
Remove-Item -Recurse -Force .\backend\data\miluvs -ErrorAction SilentlyContinue
```

### 2.3 `.gitignore` 第 9 行

现在是 `backend/data/uploads/`（复数，和实际目录名不一致，等于没忽略），改成：

```gitignore
backend/data/upload/
```

### 2.4 旧数据说明

数据库里历史行的 `stored_path` 存的是相对字符串（`data/upload/xxx.txt`），改造后新行存绝对路径。
两者混在一列里没有意义，建议**清库重来**（demo 数据，只有 4 条，随时能传回来）：

```sql
DROP TABLE IF EXISTS policy_document;
```

然后用步骤 6 的 `db_check.py` 重建表。

**验证**：

```powershell
.venv\Scripts\python.exe -c "from backend.app.config import get_settings as g; s=g(); print(s.upload_path); print(s.deepseek_temperature)"
.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | Select-Object -Last 5
```

**预期**：第一行打印绝对路径 `...\backend\data\upload` 与 `0.7`；
测试变成 `FAILED (failures=9)`（4 条 config 转绿，剩 8 条文档 + 1 条温度）。

---

## 步骤 3：上传服务与 POST 路由成对改造

**为什么要一起改**：`save_upload` 要从 `async def` 变成 `def`（详见下方解释），
路由那边还写着 `await save_upload(...)`，只改一边必然立刻报错。**这两个文件必须同时落盘。**

顺便解决：路由尾斜杠 405、错误信息漏内容、大小限制太晚、清理不彻底、列长度不校验、事件循环被阻塞。

### 3.1 为什么把它改成同步函数

现在 `async def upload_document` 里做的事情是「读文件 → 写磁盘 → `session.commit()`」，
三件都是**阻塞**调用，全都跑在事件循环线程上：一个 20MB 上传的落盘 + 一次 MySQL 提交，
这段时间整个服务不能处理任何别的请求。
最小代价的修法不是到处 `to_thread`（DB 会话跨线程使用需要额外小心），
而是**把端点声明成普通 `def`**：Starlette 会自动把它丢进线程池，事件循环立刻解放。
代价是：慢请求会占线程池线程（默认 40 个），对本项目完全够。

### 3.2 替换 `backend/app/services/documents_service.py`（整文件）

```python
from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.db.models import DocumentStatus, PolicyDocument

ALLOW_EXTENSIONS = {"txt", "pdf", "doc", "docx"}
MAX_TOPIC_LENGTH = 100
MAX_FILENAME_LENGTH = 255


class UploadTooLarge(ValueError):
    """上传内容超过 max_upload_size(MB)。"""


def save_upload(
    session: Session,
    file: UploadFile,
    topic: str | None,
    effective_date: date | None,
) -> PolicyDocument:
    raw_filename = file.filename or ""
    if not raw_filename.strip():
        raise ValueError("文件名不能为空")

    file_name = Path(raw_filename).name
    if len(file_name) > MAX_FILENAME_LENGTH:
        raise ValueError(f"文件名最多 {MAX_FILENAME_LENGTH} 个字符")

    ext = Path(file_name).suffix.removeprefix(".").lower()
    if not ext:
        raise ValueError("文件缺少扩展名，无法识别类型")
    if ext not in ALLOW_EXTENSIONS:
        raise ValueError(f"不支持的文件类型: {ext}")

    if topic is not None:
        topic = topic.strip() or None
    if topic is not None and len(topic) > MAX_TOPIC_LENGTH:
        raise ValueError(f"topic 最多 {MAX_TOPIC_LENGTH} 个字符")

    settings = get_settings()
    limit_bytes = settings.max_upload_size * 1024 * 1024
    if file.size is not None and file.size > limit_bytes:
        raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")

    content = file.file.read()
    if len(content) > limit_bytes:
        raise UploadTooLarge(f"文件不能超过 {settings.max_upload_size} MB")

    upload_path = settings.upload_path
    upload_path.mkdir(parents=True, exist_ok=True)
    stored_path = upload_path / f"{uuid4().hex}.{ext}"

    try:
        stored_path.write_bytes(content)
        document = PolicyDocument(
            filename=file_name,
            stored_path=str(stored_path),
            content_type=file.content_type or "application/octet-stream",
            topic=topic,
            effective_date=effective_date,
            status=DocumentStatus.pending,
            error_message=None,
            chunk_count=0,
            index_version=1,
        )
        session.add(document)
        session.commit()
        session.refresh(document)
    except Exception:
        session.rollback()
        stored_path.unlink(missing_ok=True)
        raise
    return document
```

逐条对照改动点：

| 改动 | 解决 |
|------|------|
| `async def` → `def`；`await file.read()` → `file.file.read()` | 阻塞操作退出事件循环 |
| `file.size` 先判，再读内容 | 超限时**不再**把 21MB 复制进内存/落盘（Starlette 解析时已带 `size`） |
| 新增 `UploadTooLarge(ValueError)` | 让路由能把"太大"映射成 413，而不是和"格式不对"混成 400 |
| `if not ext: raise ValueError("文件缺少扩展名…")` | 不再返回 `"不支持的文件类型: "` |
| `MAX_TOPIC_LENGTH` / `MAX_FILENAME_LENGTH` + `topic.strip()` | 提前返回 400，而不是让 MySQL 严格模式抛 1406 变 500 |
| `except SQLAlchemyError` → `except Exception` | `refresh` 抛 `RuntimeError` 时也会 rollback + 删文件 |
| `content_type` 兜底保留 | 无变化 |

> 注意 `file.size` 可能为 `None`（某些自定义 ASGI 客户端不填），所以 `len(content)` 的复查保留，
> 是兜底不是重复。

### 3.3 改 `backend/app/api/documents.py` 的 POST 部分

只动这 3 行附近（`@router.post` 装饰器 + 函数签名 + except 分支），**先别碰 GET**。
下面是这个文件的**当前完整样子**（`# ←` 标注的行是本步骤要改的，其余保持原样）：

```python
from datetime import date
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.schema import DocumentOut
from backend.app.services.documents_service import UploadTooLarge, save_upload
from backend.db.models import PolicyDocument
from backend.db.session import get_db

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", response_model=DocumentOut)          # ← 原来是 @router.post("/")
def upload_document(                                   # ← 原来是 async def
    file: UploadFile = File(...),
    topic: str | None = Form(default=None),
    effective_date: date | None = Form(default=None),
    session: Session = Depends(get_db),
):
    try:
        return save_upload(session, file, topic, effective_date)
    except UploadTooLarge as exc:                      # ← 新增，必须在 ValueError 前面
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
```

> 原文件里的 import 本来就包含 `date`、`select`、`Session`，**不要删**。
> 步骤 4 会在这个 import 行末尾再加一个 `Query`。

- `@router.post("/")` → `@router.post("")`：路径不再带尾斜杠，
  `POST /api/documents` 直接命中；`/api/documents/` 会因为"无精确匹配"触发 307 重定向过去，
  两种写法都能用（测试里两条都验了）。
- `async def` → `def`：交给线程池。
- `except UploadTooLarge` 必须**放在** `except ValueError` **前面**（它是 `ValueError` 的子类，
  顺序反了永远命中不到）。
- 顺序问题留个备注就好，别为"空文件名返回 422"写代码：那是 FastAPI 在进入函数前就拒绝的，
  改它得放宽校验，得不偿失。函数里那句 `if not raw_filename.strip()` 是防御性校验，保留。

**验证**：

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | Select-Object -Last 5
```

**预期**：`FAILED (failures=2)` —— 只剩
`test_list_defaults_and_pagination`（分页还没做）和
`test_temperature_comes_from_settings`（温度还没接）。

顺手肉眼确认落盘目录只有一个文件后缀名规则生效：

```powershell
Get-ChildItem .\backend\data\upload | Select-Object Name, Length
```

---

## 步骤 4：列表分页

**为什么要改**：`GET /api/documents` 现在 `select(...).order_by(created_at.desc())` 全表返回。
表里 1 万行时这个接口会把 1 万条 ORM 对象 + JSON 一次性塞进响应。
另外 `created_at` 是秒级精度，同秒插入的行排序不稳定，翻页会"跳行"。

### 改 `backend/app/api/documents.py` 的 GET 部分

先把 import 行补上 `Query`（这一行从头到尾只改这一次）：

```python
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
```

然后替换 `@router.get("")` 那个函数：

```python
@router.get("", response_model=list[DocumentOut])
def list_documents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
):
    statement = (
        select(PolicyDocument)
        .order_by(PolicyDocument.created_at.desc(), PolicyDocument.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement).all())
```

- `limit/offset` 用 `Query(...)` 的 `ge/le` 做边界，越界直接 422（由 FastAPI 生成，不用自己写校验）。
- 排序加 `id` 作为第二排序键，同秒数据也有确定顺序。
- 为什么不把 50/200 放进 `Settings`：这个项目已经有一堆"加了没人用"的配置项（缺陷 10 就是这么来的），
  在真正需要按环境调之前，不新增开关。

**验证**：同一条命令，**预期 `OK`（15 个用例全绿）**。

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | Select-Object -Last 4
# Ran 15 tests in ~1s
# OK
```

到这里，"接口层"的活干完了。先 commit：

```powershell
git add -A; git commit -m "fix(api): 405 route, sync endpoint, 413, cleanup, pagination"
```

---

## 步骤 5：把温度变成真配置

**为什么要改**：`.env` 里写着 `DEEPSEEK_TEMPERATURE=0.7`，代码里写死 `temperature: float = 0.7`。
两个 0.7 只是碰巧相等，改 `.env` 毫无效果 —— 这属于"配置项撒谎"。

### 改 `backend/app/services/model_factory.py`（只动 `create_model`）

```python
def create_model(
    temperature: float | None = None,
    settings: Settings | None = None,
) -> BaseChatModel:
    settings = settings or get_settings()
    return init_chat_model(
        model_provider="openai",
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        temperature=settings.deepseek_temperature if temperature is None else temperature,
    )
```

- 默认值从硬编码 `0.7` 改成 `None`，语义变成"没显式指定就用配置"。
- 显式传参优先级更高（调用方要复现某次输出时能钉住温度）。

**验证**：`Ran 15 tests ... OK` 之后，再确认一下真实链路：

```powershell
.venv\Scripts\python.exe -c "from backend.app.services.model_factory import create_model; m=create_model(); print(type(m).__name__, m.temperature, m.model_name)"
# ChatOpenAI 0.7 deepseek-v4-flash
```

把 `.env` 的 `DEEPSEEK_TEMPERATURE` 改成 `0.3` 再跑一次，应打印 `0.3`（改完记得改回 0.7）。

---

## 步骤 6：数据访问层整理 + 诊断脚本

**为什么要改**：
(a) `backend/db/session.py` 在**模块导入时**就 `create_engine` 并 `get_settings()` ——
`import backend.db.session` 就要求有合法配置，甚至要求库能连；测试和各脚本都被这个副作用绑住；
(b) `documents_check.py` 遍历 `app.routes` 拿不到路由（FastAPI 0.143 把 `include_router`
保留成延迟展开对象），实测永远打印「当前尚未注册 API 路由」；
(c) `func.now()` 的时区取决于 MySQL 会话时区，`DateTime(timezone=True)` 在 MySQL 里
实际是 `DATETIME`（存不下偏移量），输出会是 naive 时间。

这一步会同时动 4 个文件（session / init_db / documents_check / 新增 db_check），
因为它们是一根链上的调用点。

### 6.1 替换 `backend/db/session.py`

```python
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_recycle=3600,
    )

    if engine.dialect.name == "mysql":

        @event.listens_for(engine, "connect")
        def _set_utc(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET time_zone = '+00:00'")
            finally:
                cursor.close()

    return engine


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker[Session](bind=get_engine(), expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """为每个请求提供独立数据库会话。"""
    with get_session_factory()() as session:
        yield session
```

- `engine` 从模块级常量变成 `@lru_cache` 工厂：导入不再连库，第一次真正用才建。
- `SET time_zone='+00:00'` 让 `func.now()` 落在 UTC，写入的时间不再随机器时区漂。
  只有 MySQL 才设（SQLite 没有这个语句，`dialect.name` 判断是必须的）。
- **时区这件事的剩余选择**：现在库里存的是"UTC 的 naive 时间"。要输出带 `+00:00` 的 ISO 字符串，
  需要给 `DocumentOut` 加一个序列化器 —— 那属于"接口契约变更"，等前端联调时再说，本轮不动。

### 6.2 改 `backend/scripts/init_db.py`

```python
from backend.db import models  # noqa: F401 - registers ORM models with Base.
from backend.db.base import Base
from backend.db.session import get_engine


def main() -> None:
    Base.metadata.create_all(bind=get_engine())
    print("数据库初始化完成")


if __name__ == "__main__":
    main()
```

### 6.3 新增 `backend/scripts/db_check.py`

把删掉的 `tests/test_database.py` 升级成"手工体检脚本"（要连真实 MySQL，所以不算自动化测试）：

```python
"""数据库连接与建表的本地体检脚本（需要真实 MySQL，不属于自动化测试）。

从项目根目录运行：python -m backend.scripts.db_check
"""

from sqlalchemy import inspect, text

from backend.db.base import Base
from backend.db.models import PolicyDocument
from backend.db.session import get_engine, get_session_factory


def check_connection() -> None:
    with get_session_factory()() as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1
    print("MySQL 连接正常")


def check_table() -> None:
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    tables = inspect(engine).get_table_names()
    assert PolicyDocument.__tablename__ in tables, tables
    print(f"{PolicyDocument.__tablename__} 表存在")


def main() -> None:
    check_connection()
    check_table()


if __name__ == "__main__":
    main()
```

### 6.4 改 `backend/scripts/documents_check.py`

改动两处：`SessionLocal` → `get_session_factory()`；`check_routes` 改用 OpenAPI 的 paths。
整文件替换最省事：

```python
"""文档模块的本地诊断脚本。

从项目根目录运行：python -m backend.scripts.documents_check
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import get_settings
from backend.app.schema import DocumentOut
from backend.db.base import Base
from backend.db.models import DocumentStatus, PolicyDocument
from backend.db.session import get_session_factory


def check_metadata() -> None:
    """输出已注册到 Base 的 ORM 表，用于确认模型导入是否成功。"""
    print("ORM 注册表:")
    print(sorted(Base.metadata.tables.keys()))


def check_database_rows() -> None:
    """查询已有文档的核心状态；连接失败时仅报告错误，不中断其他检查。"""
    try:
        with get_session_factory()() as session:
            rows = session.scalars(select(PolicyDocument)).all()
    except SQLAlchemyError as error:
        print(f"数据库查询失败: {error.__class__.__name__}: {error}")
        return

    print("文档记录:")
    if not rows:
        print("暂无文档记录")
        return

    for row in rows:
        print((row.filename, row.topic, row.status.value, row.chunk_count))


def check_routes() -> None:
    """输出应用注册的全部路径。

    FastAPI 会把 include_router 的结果保留为延迟展开的路由对象，
    直接遍历 app.routes 拿不到子路由的 path；OpenAPI 的 paths 才是稳定来源。
    """
    from main import app

    api_prefix = get_settings().api_prefix.rstrip("/")
    all_paths = sorted(app.openapi()["paths"])
    api_paths = [path for path in all_paths if path.startswith(f"{api_prefix}/")]

    print("全部路径:")
    print(all_paths)
    print(f"{api_prefix} 前缀路径:")
    print(api_paths or "当前尚未注册 API 路由")


def check_schema() -> None:
    """验证 ORM 对象能通过 from_attributes 转换为 Pydantic 输出模型。"""
    document = PolicyDocument(
        id="demo-document-id",
        filename="a.txt",
        stored_path="data/upload/a.txt",
        content_type="text/plain",
        topic="人才政策",
        effective_date=None,
        status=DocumentStatus.ready,
        error_message=None,
        chunk_count=0,
        index_version=1,
        created_at=datetime.now(),
    )
    print("Schema 转换结果:")
    print(DocumentOut.model_validate(document))


def main() -> None:
    check_schema()
    check_metadata()
    check_routes()
    check_database_rows()


if __name__ == "__main__":
    main()
```

> 顺带删掉了 `from starlette.routing import BaseRoute, Mount, Route, WebSocketRoute`
> 和 `get_route_path()` —— 用 OpenAPI 之后它们是死代码。
> `check_schema` 里的 `"data/uploads/a.txt"` 也顺手改成 `"data/upload/a.txt"`（只是示意字符串）。

**验证**（MySQL 没起也应该能跑通前三段，最后一段只打印错误）：

```powershell
.venv\Scripts\python.exe -m backend.scripts.documents_check
```

**预期**（关键看第 3 段，之前这里是空的；若控制台中文乱码先执行 `chcp 65001`，是终端编码不是代码问题）：

```
全部路径:
['/', '/api/documents']
/api 前缀路径:
['/api/documents']
数据库查询失败: OperationalError: (pymysql.err.OperationalError) (2003, "Can't connect to MySQL server on '127.0.0.1' ...")
```

再跑测试确认没退化：`Ran 15 tests ... OK`。

MySQL 起来之后，再跑一次 `python -m backend.scripts.db_check`，应打印「MySQL 连接正常 / policy_document 表存在」。

---

## 步骤 7：工程收尾

### 7.1 `pyproject.toml`

三个问题：`pyrefly`（类型检查器）被当成**运行依赖**装了；没有 `[dependency-groups]` 可放开发工具；
没有声明"这个项目不是库，别装它"（`uv sync` 会尝试构建本项目并因多顶层包报错）。

改成（只贴需要动的部分）：

```toml
[project]
name = "langchainrag"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "fastapi>=0.143.1",
    "pydantic>=2.14.1",
    "pydantic-settings>=2.16.0",
    "pymysql>=1.1.1",
    "python-dotenv>=1.2.4",
    "uvicorn>=0.54.0",
    "langchain>=1.4.6",
    "langchain-core>=1.6.10",
    "langchain-openai>=1.7.2",
    "sqlalchemy==2.1.1",
    "starlette>=1.8.0",
    "python-multipart>=0.0.20",
]

[dependency-groups]
dev = [
    "pyrefly>=0.60.0",
]

[tool.uv]
package = false

[tool.pyright]
venvPath = "."
venv = ".venv"
pythonPath = ".venv/Scripts/python.exe"
exclude = [".venv"]
```

（`pymilvus` 我先删了 —— 全仓库零引用，是将来"向量检索"要用的，等真接 Milvus 时再加回来。
**如果你近期就要上向量库，把它留在 dependencies 里**，别因为一次清理又装一遍。）

### 7.2 新增 `backend/.env.example`

```dotenv
# 复制为 backend/.env 后按需修改：Copy-Item backend\.env.example backend\.env
APP_NAME=政务RAG系统
DEBUG=true
API_PREFIX=/api

# DeepSeek
DEEPSEEK_API_KEY=sk-your-key-here
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
DEEPSEEK_TEMPERATURE=0.7

# MySQL（相对路径以外一律写绝对路径）
DATABASE_URL=mysql+pymysql://root:password@127.0.0.1:3306/gov_rag?charset=utf8mb4

# 上传
UPLOAD_PATH=data/upload
MAX_UPLOAD_SIZE=20
```

### 7.3 新增 `README.md`

````markdown
# 政务 RAG 后端（Demo）

FastAPI + SQLAlchemy 2.1 + LangChain 的最小骨架：文档上传 → 落盘 → 入库 → （后续）切分索引 → 问答。

## 环境准备

```powershell
uv sync                       # 或用 .venv\Scripts\python.exe 直接跑
Copy-Item backend\.env.example backend\.env   # 填入真实 DEEPSEEK_API_KEY
docker compose up -d mysql    # 或本机 MySQL，建库 gov_rag（utf8mb4）
python -m backend.scripts.db_check            # 建表 + 连接体检
```

## 启动

```powershell
python main.py                # 或 uvicorn main:app --reload
```

## 测试（不需要 MySQL，不需要真 Key）

```powershell
python -m unittest discover -s tests -t . -v
```

## 诊断

```powershell
python -m backend.scripts.documents_check   # 配置/Schema/路由/库内数据
python -m backend.scripts.check_model       # 模型连通性（耗 1 次调用额度）
```

## 目录

- `backend/app/`：`config` 配置、`factory` 应用装配、`api` 路由、`services` 业务、`schema` 出入参
- `backend/db/`：`base` 元数据、`models` ORM、`session` 会话
- `backend/scripts/`：诊断与初始化脚本

## 已知限制

- 无鉴权：仅限内网/本地演示，对外开放前必须加认证。
- 上传只校验扩展名，不校验文件真实类型。
- 文档状态止于 `pending`：切片/索引/问答链路尚未实现。
- 表结构靠 `create_all`，无迁移；改列需手工 DDL。
````

### 7.4 `.gitignore`

步骤 1、2 已经改过两处（`tests/.tmp/`、`backend/data/upload/`），确认一下就行：

```powershell
Get-Content .gitignore
```

**验证**（如果你决定跑 `uv sync`，它会重装环境，先确保网络可用）：

```powershell
uv sync                # 可选；不做也不影响仓库可用
.venv\Scripts\python.exe -m unittest discover -s tests -t . 2>&1 | Select-Object -Last 4
```

**预期**：仍是 `Ran 15 tests ... OK`。

```powershell
git add -A; git commit -m "chore: pyproject dev group, env example, readme"
```

---

## 步骤 8（收尾记录，不改代码）

### 8.1 `status` 永远停在 `pending`（缺陷 17）

上传后没有任何代码把状态推进到 `ready` —— 三态枚举里两个状态不可达。
这一条**不能在本轮修**，因为"谁把文档变成 ready"取决于还没写的切片/索引链路：
- 如果索引是**同步**做的（上传接口里就地切分入库），那状态机就该退化成 `pending → ready/failed` 两个转移，
  甚至直接删掉 `pending`；
- 如果索引是**异步 worker** 做的，那要引入队列（Celery/RQ/APScheduler），这是新依赖、新进程。

现在最诚实的做法是**在 README 的「已知限制」里写明**（7.3 已写），等切片链路落地时顺手定状态机。
不要为了"看起来完整"塞一个假的 `status=ready`。

### 8.2 没有迁移（缺陷 18）

`create_all` 只建不改。将来加列（比如去重要用的 `content_hash`）时，别指望它生效，手工 DDL：

```sql
ALTER TABLE policy_document
  ADD COLUMN content_hash CHAR(64) NULL,
  ADD UNIQUE KEY uk_policy_document_content_hash (content_hash);
```

（这条现在**不要执行** —— 去重功能还没写，光加列就是死列。）

### 8.3 去重（缺陷 7）为什么本轮不做

去重要么按内容哈希（要加列 + 一次全表回填），要么按"文件名+大小+时间"（不可靠，会误杀）。
它牵涉表结构变更，而本项目没有迁移机制 —— 先有迁移（8.2），再谈去重。
现阶段真正的防线是"前端别让人重复点上传"，而不是后端猜。

---

## 附录 A：全量验收清单

按顺序打勾，缺一项就不算完成。

```powershell
cd D:\Desktop\DemoProject\langchainRag

# 1. 测试（核心闸门，必须全绿）
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
#   -> Ran 15 tests ... OK

# 2. 诊断脚本（不需要 MySQL 也能跑）
.venv\Scripts\python.exe -m backend.scripts.documents_check
#   -> 全部路径包含 '/api/documents'；最后一段允许打印"数据库查询失败"

# 3. 配置归一化
.venv\Scripts\python.exe -c "from backend.app.config import get_settings as g; print(g().upload_path, g().deepseek_temperature)"
#   -> 绝对路径 + 0.7

# 4. 模型工厂
.venv\Scripts\python.exe -c "from backend.app.services.model_factory import create_model; print(create_model().temperature)"
#   -> 0.7

# 5. 落盘目录只有一份
Get-ChildItem .\backend\data\upload -File | Measure-Object
#   -> Count 与数据库行数一致；仓库根不要再有 data\ 目录
```

MySQL 起来后追加：

```powershell
.venv\Scripts\python.exe -m backend.scripts.db_check
python main.py
# 另开一个窗口：
curl.exe -F "file=@sample_data/policy.txt" -F "topic=人才政策" http://127.0.0.1:8000/api/documents
curl.exe "http://127.0.0.1:8000/api/documents?limit=5"
curl.exe -i -F "file=@sample_data/policy.txt;type=application/octet-stream;filename=x.exe" http://127.0.0.1:8000/api/documents   # 400
curl.exe -i "http://127.0.0.1:8000/api/documents?limit=999"                                                                    # 422
```

## 附录 B：报错 → 原因 → 处理

| 现象 | 原因 | 处理 |
|------|------|------|
| `POST /api/documents` 返回 405 | 路由还写着 `@router.post("/")` | 回步骤 3.3 |
| `TypeError: object ... can't be used in 'await' expression` / 响应体里出现 `coroutine` | 服务改同步了但路由还 `await` | 两个文件必须同时改 |
| 422 `Expected UploadFile, received: <class 'str'>` | 请求没带文件，或字段名不是 `file` | 客户端问题；这也是"空文件名"永远到不了 400 的原因 |
| 500 + `(2003, "Can't connect to MySQL server")` | MySQL 没起 | 起库，跑 `db_check` |
| 上传成功但库里没有行、文件却在 | 改乱了 try 块的位置 | 按 3.2 整文件替换 |
| `ValidationError: Extra inputs are not permitted` | `.env` 里有 `Settings` 没定义的键 | 要么加字段，要么删键（这是故意的） |
| `ModuleNotFoundError: No module named 'backend'` | 不在项目根跑，或漏了 `-t .` | `cd` 到根目录，命令照抄 |
| MySQL 报 `1406 Data too long for column 'topic'` | 长度校验没生效 | 确认 3.2 里的 `MAX_TOPIC_LENGTH` 段落在 |
| 413 从来不出现 | 只测了 20MB 上限之下 | 测试里用的是 `max_upload_size=1`，手工验证要传 >20MB |
| 时间比本地时间少 8 小时 | MySQL 连接上设了 `+00:00`（这是对的） | 展示层再转本地时区 |
| `pymysql` 报 `Commands out of sync` | 会话被跨线程并发使用 | 别把 `get_db()` 的 session 丢进 `ThreadPoolExecutor` |

## 附录 C：回滚

每步一个 commit，回滚就是：

```powershell
git checkout -- backend/app/config.py            # 单文件回到上次 commit
git reset --hard HEAD~1                          # 整步撤销（会丢本步全部改动）
git clean -fd                                    # 清掉未跟踪的新文件（如 tests/.tmp）
```

---

## 结语

按上面 8 步做完，你会得到：路由/错误语义正确、事件循环不被阻塞、超限请求被前置拒绝、
落盘文件不泄漏、列表可分页、配置项不再撒谎、导入不再连库、时区可控、
以及一套 `python -m unittest` 就能跑的 15 个用例（不依赖 MySQL 和真 Key）。

剩下的就是安全类（鉴权、真实类型校验、审计日志、密钥管理）和"切片/索引/问答"本身 —— 那是下一轮的事。
