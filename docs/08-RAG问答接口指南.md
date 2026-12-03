# 08｜RAG 问答接口：召回 → 生成 → 引用溯源

> 2026-11-02 编写。本文带你把系统的**核心缺口**补上：`POST /api/ask` 语义检索 + 大模型生成 + 引用来源。
> 本指南遵循「先写测试看红灯 → 再实现看绿灯 → 端到端验收」的节奏，代码均对照当前代码库（`backend/`、`frontend/`）可直接落地。
> 相关背景：[07-上传后切片入库队列](07-上传后切片入库队列修复与验收指南.md) 讲的是「文档 → 分块 → 向量入库」，本文讲的是入库**之后**的「提问 → 检索 → 回答」。

---

## 1. 目标与现状

### 1.1 目标

新增一个问答端点，输入问题，返回「答案 + 它依据了哪些知识库片段（来源）」：

```text
POST /api/ask
  → 问题向量化（embed_query）
  → search_chunks：在 Milvus 里召回最相似的 top_k 个分块
  → 拼提示词（分块上下文 + 问题 + 「按 [编号] 引用」的指令）
  → invoke_text：DeepSeek 生成答案
  → 用 MySQL 补全来源文档的文件名/主题
  → 返回 { answer, sources: [{document_id, seq, content, score, filename, topic}] }
```

### 1.2 现状：积木已全部就位，只差串起来

| 能力 | 位置 | 状态 |
| --- | --- | --- |
| 语义检索 | `backend/app/services/vector_store.py:133` `search_chunks` | ✅ 已实现，docstring 明写「下一阶段 /ask 的基础」 |
| 模型生成 | `backend/app/services/model_factory.py:30` `invoke_text` | ✅ 已实现（异步） |
| 模型创建 | `backend/app/services/model_factory.py:12` `create_model` | ✅ 已实现 |
| 鉴权 | `backend/app/security.py` `get_current_user` / `require_role` | ✅ 已实现 |
| 限流 | `backend/app/rate_limit.py` `limiter` | ✅ 已实现 |
| 审计 | `backend/app/services/audit.py` `record_audit` | ✅ 已实现 |
| 统一响应 | `backend/app/schema.py` `ApiResponse` | ✅ 已实现 |

所以本文**不新建任何基础设施**，只新增：schema 模型 + 一个 service + 一个路由 + 注册 + 测试 +（可选）前端页。

---

## 2. 接口契约设计

### 2.1 请求

```json
POST /api/ask
Authorization: Bearer <token>
Content-Type: application/json

{ "question": "高校毕业生落户需要什么条件？", "top_k": 5 }
```

- `question`：必填，去首尾空白后非空，长度 ≤ 2000。
- `top_k`：可选，召回数量，默认 5，范围 1~20。

### 2.2 响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "answer": "根据 [1] 的说明，高校毕业生需在本市就业并连续缴纳社保满 6 个月。",
    "sources": [
      {
        "document_id": "3f2a...",
        "seq": 0,
        "content": "高校毕业生落户需在本市就业并连续缴纳社保满 6 个月。",
        "score": 0.93,
        "filename": "人才落户政策.txt",
        "topic": "人才政策"
      }
    ]
  }
}
```

### 2.3 状态码

| 状态 | 含义 |
| --- | --- |
| 200 | 成功（即使召回为空，模型也会回答「知识库中没有相关信息」） |
| 401 | 未登录 / token 无效 |
| 403 | 已登录但角色不允许（当前三类角色均可提问，实际不会出现） |
| 422 | `question` 为空或超长、`top_k` 越界 |
| 429 | 超过限流（30 次/分钟） |
| 502 | 召回（embedding/Milvus）或生成（DeepSeek）依赖故障 |

### 2.4 设计决策（为什么这样做）

1. **抽独立 `qa_service`**：路由只做「入参校验 + 调 service + 审计」，召回/提示词/生成/引用整理的细节都收敛在 service 里，单测好 mock、路由好读。与现有 `documents_service` / `purge_service` 分层一致。
2. **鉴权用 `require_role(admin, uploader, viewer)`**：三类角色都能提问（政务问答本应对所有登录用户开放），写成 `require_role` 而不是裸 `get_current_user`，是为了显式声明「只允许已登录用户」的 RBAC 语义。
3. **异步**：`invoke_text` 是 `async def`（内部 `model.ainvoke`），所以路由与 service 都得是 `async def`。
4. **依赖故障统一 502**：embedding/Milvus/DeepSeek 任一挂掉，都是「用户问题没毛病、下游依赖出问题」，按现有 `process` 接口惯例返回 502，而不是 500。
5. **召回为空不报错**：刚启动、还没任何文档入库时，`search_chunks` 返回空列表，模型会按提示词回答「知识库中没有相关信息」，端点依然 200——避免「知识库空 = 接口 500」的坏体验。

---

## 3. 第一步：先写回归测试（红灯）

先写 `tests/test_ask_api.py`，用 mock 替换「召回」与「生成」两条真实依赖（不碰 Milvus / DeepSeek / 真实 MySQL）。跑一遍应看到**红灯**（`No module named backend.app.api.ask`）。

创建 `tests/test_ask_api.py`：

```python
"""RAG 问答接口自动化测试：mock 召回与生成，不依赖 Milvus/DeepSeek/真实 MySQL。

运行：.venv\Scripts\python.exe -m pytest tests/test_ask_api.py -q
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


# search_chunks 的返回形状（见 vector_store.py:133 的 docstring）。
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

        # 内存 SQLite + StaticPool，与 test_documents_api.py 同一套写法。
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
```

**为什么 mock 打到 `backend.app.services.qa_service.xxx`？** 和 07 指南里「patch 要打到实际使用 `.delay` 的模块」同理：`qa_service` 顶部 `from ...vector_store import search_chunks`、`from ...model_factory import invoke_text`，Python 把名字绑定在 `qa_service` 命名空间；只 patch `vector_store.search_chunks` 拦不住 service 里已绑定的对象。

先跑一次，确认红灯：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_ask_api.py -q
```

预期报 `ModuleNotFoundError: No module named 'backend.app.api.ask'`（或 `qa_service` 不存在）。

---

## 4. 第二步：schema 模型

编辑 `backend/app/schema.py`，两步：

**改动 A｜补 pydantic 导入**，第 4 行：

```python
from pydantic import BaseModel, ConfigDict, Field, field_serializer
```

改为：

```python
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator
```

**改动 B｜文件末尾追加三个模型**：

```python
class AskRequest(APIModel):
    """问答请求体：问题 + 召回数量。"""

    question: str = Field(max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("question")
    @classmethod
    def _strip_and_require_non_empty(cls, value: str) -> str:
        """去掉首尾空白；空白问题直接判为非法（422）。"""
        value = value.strip()
        if not value:
            raise ValueError("问题不能为空")
        return value


class AskSource(APIModel):
    """答案引用的单个知识库分块。"""

    document_id: str
    seq: int
    content: str
    score: float
    filename: str | None = None
    topic: str | None = None


class AskResponse(APIModel):
    """问答响应：答案 + 引用来源列表。"""

    answer: str
    sources: list[AskSource]
```

要点：
- `extra="forbid"` 由基类 `APIModel` 继承而来，前端多传字段会 422。
- `field_validator` 在 Field 约束（`max_length=2000`）之后执行，先拦超长、再拦空白，顺序正确。

---

## 5. 第三步：qa_service

新建 `backend/app/services/qa_service.py`：

```python
"""RAG 问答服务：召回 → 拼提示词 → 生成 → 整理引用来源。

把「检索」和「生成」两条现有能力串成一次问答，供 /api/ask 调用。
路由只拿 (answer, sources)，召回/提示词/生成/引用的细节都收敛在这里。
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.vector_store import search_chunks
from backend.db.models import PolicyDocument


class QaError(Exception):
    """问答链路失败（召回 / 生成阶段的依赖异常）。"""


def _build_prompt(question: str, hits: list[dict[str, Any]]) -> str:
    """把召回分块拼成带 [编号] 的上下文，要求模型按编号引用、不知则明说。"""
    if not hits:
        context = "（知识库中暂无相关内容）"
    else:
        context = "\n\n".join(f"[{i}] {hit['content']}" for i, hit in enumerate(hits, start=1))

    return (
        "你是政务政策问答助手。请严格依据下面提供的知识库片段回答用户问题，"
        "不要使用片段之外的信息；回答时在引用处用 [编号] 标注对应片段；"
        "若知识库片段无法回答该问题，请明确说明“知识库中没有相关信息”，不要编造。\n\n"
        f"知识库片段：\n{context}\n\n"
        f"用户问题：{question}\n\n"
        "回答："
    )


async def ask_question(
    question: str,
    *,
    top_k: int = 5,
    session: Session,
    settings: Settings | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """执行一次 RAG 问答，返回 (answer, sources)。

    sources 元素：{"document_id","seq","content","score","filename","topic"}，
    其中 filename/topic 从 MySQL 补全（文档可能已被删，此时为 None）。
    """
    settings = settings or get_settings()

    # 1) 召回：把问题向量化后在 Milvus 里找最相似的 top_k 个分块。
    try:
        hits = search_chunks(question, top_k=top_k, settings=settings)
    except Exception as exc:
        raise QaError(f"向量检索失败：{exc}") from exc

    # 2) 生成：基于召回分块拼提示词，交给 DeepSeek。
    model = create_model(settings=settings)
    prompt = _build_prompt(question, hits)
    try:
        answer, _ = await invoke_text(model, prompt)
    except Exception as exc:
        raise QaError(f"模型生成失败：{exc}") from exc

    # 3) 引用：用 MySQL 补上文件名/主题，让来源可读。
    doc_ids = {h["document_id"] for h in hits}
    docs: dict[str, PolicyDocument] = {}
    if doc_ids:
        docs = {
            d.id: d
            for d in session.scalars(
                select(PolicyDocument).where(PolicyDocument.id.in_(doc_ids))
            ).all()
        }

    sources: list[dict[str, Any]] = []
    for h in hits:
        doc = docs.get(h["document_id"])
        sources.append(
            {
                "document_id": h["document_id"],
                "seq": h["seq"],
                "content": h["content"],
                "score": h["score"],
                "filename": doc.filename if doc else None,
                "topic": doc.topic if doc else None,
            }
        )

    return answer, sources
```

要点：
- `ask_question` 是 `async def`：因为它要 `await invoke_text(...)`。
- 召回失败与生成失败分开包 `QaError`，路由统一转 502；`from exc` 保留原始异常链，方便排查。
- 引用补全用一次 `IN` 查询取回所有相关文档，避免逐条查库（与 `chunks.py:66` 的写法一致）。

---

## 6. 第四步：ask 路由

新建 `backend/app/api/ask.py`：

```python
"""RAG 问答接口：召回 + 生成，返回答案与引用来源。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, AskRequest, AskResponse, AskSource
from backend.app.security import require_role
from backend.app.services.audit import record_audit
from backend.app.services.qa_service import QaError, ask_question
from backend.db.models import Role, User
from backend.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ask", tags=["ask"])


@router.post("", response_model=ApiResponse[AskResponse])
@limiter.limit("30/minute")  # 问答含 embedding + 生成，比纯读接口限流更严
async def ask_endpoint(
    request: Request,
    body: AskRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    """语义检索 + 大模型生成回答，附带引用来源；任意登录用户可用。"""
    try:
        answer, sources = await ask_question(
            body.question,
            top_k=body.top_k,
            session=session,
        )
    except QaError as exc:
        logger.exception("问答失败：%s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    record_audit(
        session,
        user=current_user,
        action="ask",
        resource_type="policy_document",
        detail=body.question[:200],
        request=request,
    )

    return ApiResponse(
        data=AskResponse(answer=answer, sources=[AskSource(**s) for s in sources])
    )
```

要点：
- `body: AskRequest` 走 JSON 请求体；FastAPI 自动做 422 校验（复用 §4 的 validator）。
- `require_role(Role.admin, Role.uploader, Role.viewer)` = 三个角色都可提问。
- `action="ask"` 写审计，`detail` 只存问题前 200 字，避免审计表被超长问题塞爆。

---

## 7. 第五步：factory 注册路由

编辑 `backend/app/factory.py`：

**改动 A｜导入**，第 8 行：

```python
from backend.app.api import auth, chunks, documents
```

改为：

```python
from backend.app.api import ask, auth, chunks, documents
```

**改动 B｜注册**，在 `app.include_router(chunks.router, ...)`（第 64 行）之后加一行：

```python
    app.include_router(ask.router, prefix=settings.api_prefix)
```

---

## 8. 第六步：跑通测试（绿灯）

```powershell
.venv\Scripts\python.exe -m pytest tests/test_ask_api.py -q
```

预期全部通过。再跑一遍全量测试，确认没破坏已有链路：

```powershell
.venv\Scripts\python.exe -m pytest -q
```

> 如果 `test_ask_requires_auth` 或 422/502 断言失败，逐条对照 §3 的 mock 目标路径与 §4 的 validator 名称，最常见错误是把 `search_chunks`/`invoke_text` patch 错了模块。

---

## 9. 第七步：端到端验收（真实环境）

这一步需要真实依赖，用来证明「真的能问答」。前置条件（与上传入库共用）：

- MySQL、Redis、Milvus 已启动（`docker ps`）。
- `backend/.env` 已配 `deepseek_api_key`、`embedding_base_url`、`embedding_api_key`、`milvus_uri` 等（**不要泄露这些值**）。
- 已有至少一份文档入库为 `ready`（否则只能验证「空知识库也能回答无信息」）。

### 9.1 起服务

```powershell
.venv\Scripts\python.exe main.py
```

### 9.2 拿 token

```powershell
$body = @{ username = "admin"; password = "你的密码" }
$token = (Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/auth/token -Body $body).data.access_token
```

### 9.3 提问

```powershell
$headers = @{ Authorization = "Bearer $token" }
$ask = @{ question = "高校毕业生落户需要什么条件？"; top_k = 5 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/ask -Headers $headers -Body $ask -ContentType "application/json"
```

### 9.4 验收清单

- [ ] 返回 `code=0`，`data.answer` 是自然语言答案，且引用处带 `[编号]`。
- [ ] `data.sources` 非空，每项 `document_id/seq/content/score/filename/topic` 齐全，`score` 与答案引用编号对应。
- [ ] 审计表新增 `action=ask`，操作者为当前用户、含来源 IP。
- [ ] 无 token 请求返回 401；空白问题返回 422；一分钟内疯狂请求触发 429。
- [ ] 停掉 Milvus 或填错 embedding 配置，提问返回 502 且带「向量检索失败」。
- [ ] 空知识库（无任何 ready 文档）时仍返回 200，答案明说「知识库中没有相关信息」。

---

## 10. 第八步（可选）：前端问答页

后端跑通后再补 UI。前端是「模块注册」结构：每个模块自报路由 + 导航项，注册到 `registry.ts` 即可，无需改外壳。

### 10.1 类型

编辑 `frontend/src/shared/types/api.ts`，末尾追加：

```typescript
export interface AskSource {
  document_id: string;
  seq: number;
  content: string;
  score: number;
  filename: string | null;
  topic: string | null;
}

export interface AskResponse {
  answer: string;
  sources: AskSource[];
}
```

### 10.2 API

新建 `frontend/src/modules/ask/api.ts`：

```typescript
import { request } from "@/shared/http/client";
import type { AskResponse } from "@/shared/types/api";

export interface AskPayload {
  question: string;
  topK?: number;
}

export async function askQuestion(payload: AskPayload): Promise<AskResponse> {
  const res = await request<AskResponse>("/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question: payload.question, top_k: payload.topK ?? 5 }),
  });
  if (!res.data) throw new Error("问答响应缺少数据");
  return res.data;
}
```

### 10.3 模块定义

新建 `frontend/src/modules/ask/index.ts`：

```typescript
import { defineComponent, h } from "vue";
import type { ModuleDefinition } from "@/modules/types";

export const AskIcon = defineComponent(() => () =>
  h("svg", { width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }, [
    h("path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }),
  ]),
);

const askModule: ModuleDefinition = {
  name: "ask",
  description: "RAG 政策问答",
  routes: [{ path: "ask", name: "ask", component: () => import("@/modules/ask/views/AskView.vue"), meta: { title: "智能问答" } }],
  navItems: [{ key: "ask", label: "智能问答", icon: AskIcon, to: "ask", order: 30 }],
};
export default askModule;
```

### 10.4 视图

新建 `frontend/src/modules/ask/views/AskView.vue`：

```vue
<script setup lang="ts">
import { ref } from "vue";

import { askQuestion } from "@/modules/ask/api";
import { ApiError } from "@/shared/http/client";
import type { AskSource } from "@/shared/types/api";

interface Turn {
  role: "user" | "assistant";
  content: string;
  sources: AskSource[];
}

const question = ref("");
const turns = ref<Turn[]>([]);
const loading = ref(false);
const error = ref("");

async function submit() {
  const q = question.value.trim();
  if (!q || loading.value) return;
  turns.value.push({ role: "user", content: q, sources: [] });
  question.value = "";
  loading.value = true;
  error.value = "";
  try {
    const result = await askQuestion({ question: q });
    turns.value.push({ role: "assistant", content: result.answer, sources: result.sources });
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "问答失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <section aria-labelledby="ask-title" class="ask">
    <div class="head">
      <div>
        <h1 id="ask-title">智能问答</h1>
        <p>基于已入库的政策文档，检索增强生成回答并标注引用来源。</p>
      </div>
    </div>

    <div class="thread card">
      <div v-if="turns.length === 0 && !loading" class="empty">
        <h2>开始提问</h2>
        <p>例如：高校毕业生落户需要满足哪些条件？</p>
      </div>
      <article v-for="(turn, i) in turns" :key="i" :class="['turn', turn.role]">
        <p class="content">{{ turn.content }}</p>
        <ul v-if="turn.sources.length" class="sources">
          <li v-for="(s, j) in turn.sources" :key="j">
            <strong>{{ s.filename ?? "关联文档已删除" }}</strong>
            <span>相似度 {{ s.score.toFixed(3) }} · #{{ s.seq + 1 }}</span>
            <p>{{ s.content }}</p>
          </li>
        </ul>
      </article>
      <p v-if="loading" class="thinking">正在检索并生成回答…</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </div>

    <form class="composer" @submit.prevent="submit">
      <textarea v-model="question" rows="2" placeholder="输入你的问题，回车发送（Shift+Enter 换行）" @keydown.enter.exact.prevent="submit"></textarea>
      <button class="btn" type="submit" :disabled="loading || !question.trim()">发送</button>
    </form>
  </section>
</template>

<style scoped>
.ask { display: flex; flex-direction: column; gap: 20px; }
.head h1 { font-size: 1.5rem; }.head p { margin-top: 6px; color: var(--text-secondary); font-size: .875rem; }
.thread { padding: 24px; min-height: 320px; display: flex; flex-direction: column; gap: 16px; }
.empty { padding: 48px 24px; text-align: center; }.empty p { margin-top: 8px; color: var(--text-secondary); }
.turn { max-width: 85%; padding: 12px 16px; border-radius: 10px; }
.turn.user { align-self: flex-end; background: var(--primary); color: #fff; }
.turn.assistant { align-self: flex-start; background: var(--surface-muted); }
.turn .content { line-height: 1.8; white-space: pre-wrap; }
.sources { margin-top: 12px; list-style: none; display: grid; gap: 8px; }
.sources li { padding: 10px 12px; border-radius: 8px; background: var(--surface); font-size: .8125rem; }
.sources span { display: block; margin: 2px 0 6px; color: var(--text-muted); }
.sources p { color: var(--text-secondary); line-height: 1.6; }
.thinking, .error { font-size: .875rem; color: var(--text-secondary); }.error { color: var(--danger); }
.composer { display: flex; gap: 12px; align-items: flex-end; }
.composer textarea { flex: 1; resize: vertical; min-height: 56px; }
</style>
```

### 10.5 注册

编辑 `frontend/src/modules/registry.ts`：

```typescript
import askModule from "@/modules/ask";
import authModule from "@/modules/auth";
import chunksModule from "@/modules/chunks";
import documentsModule from "@/modules/documents";
import type { ModuleDefinition } from "@/modules/types";

export const modules: ModuleDefinition[] = [documentsModule, chunksModule, askModule, authModule];
```

### 10.6 前端验证

```powershell
cd frontend
pnpm dev
```

浏览器登录后，导航应出现「智能问答」，提问后能看到答案与带相似度的来源片段。

---

## 11. 易错点与后续增强

### 11.1 易错点

1. **路由必须是 `async def`**：`invoke_text` 用 `await`，若写成同步 `def` 会报 `coroutine was never awaited` 或直接拿不到答案。
2. **patch 目标**：mock `search_chunks`/`invoke_text` 要打到 `backend.app.services.qa_service`，不是 `vector_store`/`model_factory`（见 §3 说明）。
3. **`invoke_text` 传入 `[prompt]`（列表）**：这是现有实现约定（LangChain 会把列表里的字符串转成 `HumanMessage`），问答里沿用即可，不要改成别的形态。
4. **同步阻塞检索**：`search_chunks` 内部 `embed_query` 与 `client.search` 是**同步**网络调用，放在 `async` 路由里会短暂阻塞事件循环。MVP 可接受；高并发时可用 `starlette.concurrency.run_in_threadpool` 包一层（可作为练习）。

### 11.2 后续增强（按价值排序）

1. **相似度阈值**：COSINE 下 `score` 越大越相似，可对低于阈值（需按 bge-m3 实际分布标定）的召回做过滤，减少「强答」。
2. **多轮对话**：请求增加 `history`，把历史问答一起拼进提示词，实现追问。
3. **流式输出**：答案走 SSE/`text/event-stream`，首 token 秒回，体验更好（需要从 `ainvoke` 换成 `astream`）。
4. **引用溯源 UI 增强**：点击来源片段跳转到文档详情 / 分块定位。
5. **token 预算截断**：召回分块总长可能超出模型上下文，按 token 预算截断并保留编号映射。
6. **README 更新**：现状表补上「问答接口已实现」，并把 auth/chunks/删除/流水线等早已实现的能力从「未实现」改回「已实现」。

---

## 12. 本次改动清单（review 用）

| 文件 | 动作 |
| --- | --- |
| `backend/app/schema.py` | 补 `Field`/`field_validator` 导入；新增 `AskRequest`/`AskSource`/`AskResponse` |
| `backend/app/services/qa_service.py` | 新建：`QaError`、`_build_prompt`、`ask_question` |
| `backend/app/api/ask.py` | 新建：`ask_endpoint` 路由 |
| `backend/app/factory.py` | 导入并注册 `ask.router` |
| `tests/test_ask_api.py` | 新建：4 个用例（成功/422/502/401） |
| `frontend/src/shared/types/api.ts` | 新增 `AskSource`/`AskResponse` |
| `frontend/src/modules/ask/{api,index}.ts`、`views/AskView.vue` | 新建问答模块 |
| `frontend/src/modules/registry.ts` | 注册 `askModule` |
