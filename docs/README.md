# langchainRag 多知识库 RAG + Graph 平台文档中心

> 基于腾讯开源项目 [WeKnora](https://github.com/Tencent/WeKnora) 设计思路构建的模块化多知识库 RAG + Graph 知识平台。  
> 开发原则：**架构先行 · 文档驱动 · 分阶段实现 · 小步验证**

---

## 一、当前开发阶段与进度看板

| 阶段 | 名称 | 状态 | 核心产出 |
| --- | --- | --- | --- |
| Phase 1（规划） | 项目分析与整体架构设计 | ✅ 已完成并确认 | `docs/01-架构设计/*` |
| **Phase 0** | **工程基线清理、迁移/测试重建与 PDF 识别评测** | ✅ 已完成 | `migrations/`、`tests/`、[PDF对比报告](./02-模块开发设计/00-PDF解析引擎实测对比报告.md) |
| **Phase 1** | **独立文档解析组件（`docparser`）抽离与封装** | ✅ 已完成（已清理全部 5 个旧解析过渡文件） | [01-Phase1-独立文档解析组件docparser设计.md](./02-模块开发设计/01-Phase1-独立文档解析组件docparser设计.md) |
| **Phase 2** | **多知识库管理与异步增量入库流水线** | ✅ 后端已实现并验证（前端 UI 已同步，构建待补跑） | [02-Phase2-多知识库管理与异步增量入库流水线设计.md](./02-模块开发设计/02-Phase2-多知识库管理与异步增量入库流水线设计.md) |
| **Phase 3** | **混合检索、Rerank 与 RAG 问答闭环（含流式对话）** | ✅ 已完成并验证（47 项单测 / `ruff` / `pyrefly` / `vue-tsc` 全通过；`vite build` 打包耗时待单独排查） | [03-Phase3-混合检索Rerank与RAG问答设计.md](./02-模块开发设计/03-Phase3-混合检索Rerank与RAG问答设计.md) |
| **Phase 4** | **GraphRAG 构建与 RAG + Graph 融合检索** | ✅ 已完成并验证（55 项单测 / `ruff` / `pyrefly` / `vue-tsc` 全通过） | [04-Phase4-GraphRAG构建与融合检索设计.md](./02-模块开发设计/04-Phase4-GraphRAG构建与融合检索设计.md) |
| **Phase 5** | **系统级验收、对账运维、部署冒烟与扩展预留验证** | ✅ 已完成并验证（67 项单测 / 82.79% 覆盖率 / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [05-Phase5-系统级验收与扩展预留设计.md](./02-模块开发设计/05-Phase5-系统级验收与扩展预留设计.md)、[06-二期扩展接入规范.md](./02-模块开发设计/06-二期扩展接入规范.md) |
| **二期 Ext-1** | **ReAct 原生 Tool Calling Agent 接入** | ✅ 已完成并验证（72 项单测 / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [07-二期-ReAct原生ToolCallingAgent设计.md](./02-模块开发设计/07-二期-ReAct原生ToolCallingAgent设计.md) |
| **二期 Ext-2** | **Auto-Wiki 知识维基引擎** | ✅ 已完成并验证（`pytest --cov` / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [08-二期-AutoWiki知识维基引擎设计.md](./02-模块开发设计/08-二期-AutoWiki知识维基引擎设计.md) |
| **二期 Ext-3A** | **外部数据源 Connectors 自动增量同步** | ✅ 已完成并验证（98 项单测 / 82.88% 覆盖率 / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [09-二期-Connectors外部数据源同步设计.md](./02-模块开发设计/09-二期-Connectors外部数据源同步设计.md) |
| **二期 Ext-3B** | **云存储/协同平台 Connectors 与定时调度** | ✅ 已完成并验证（102 项单测 / 81.76% 覆盖率 / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [10-二期-Connectors云存储与定时调度设计.md](./02-模块开发设计/10-二期-Connectors云存储与定时调度设计.md) |
| **二期 Ext-3C** | **MCP Server 与 IM Channels 接入** | ✅ 已完成并验证（105 项单测 / 81.92% 覆盖率 / `ruff` / `pyrefly` / `vue-tsc` & `vite build` 全通过） | [11-二期-MCP服务与IM渠道接入设计.md](./02-模块开发设计/11-二期-MCP服务与IM渠道接入设计.md) |

---

## 二、已确认的核心架构决策（2026-12-09）

1. **旧单库下线时机**：在 **Phase 0** 即把旧单库业务路由（`/api/documents`、`/api/chunks`、`/api/ask`）和前端 `__default_legacy__` 从应用入口下线，同时妥善保留其中有价值的文档识别与安全校验代码供 Phase 1 抽离。
2. **非第一阶段模块处理**：对当前与 RAG + Graph 核心主线无关或尚属半成品的接口（`wiki`、`wiki_pages`、`connectors`、`channels`、`mcp_server`、`agent` 等）在 **Phase 0** 物理归档/移除入口，保持核心工程极简；后续阶段再按扩展接口重新接入。
3. **数据库迁移与测试基线**：彻底重建一套干净的初始 Alembic 迁移脚本与核心自动化测试套件，不直接沿用历史碎片化迁移链。
4. **PDF 解析路线验证**：先对旧单库自带的 PDF 识别能力（PyMuPDF 版面块识别 + `pdfchain`）在本地样本上做实测基线，再对比外部独立部署的 WeKnora `docreader` 服务，以此决定 `docparser` 默认主力引擎策略。

---

## 三、文档导航

### 01-架构设计
- [01-现有项目分析与WeKnora对标.md](./01-架构设计/01-现有项目分析与WeKnora对标.md)
- [02-新旧系统架构对比与迁移方案.md](./01-架构设计/02-新旧系统架构对比与迁移方案.md)
- [03-新平台整体架构与数据模型设计.md](./01-架构设计/03-新平台整体架构与数据模型设计.md)
- [04-分阶段开发路线图.md](./01-架构设计/04-分阶段开发路线图.md)

### 02-模块开发设计
- [00-Phase0-工程基线清理与PDF解析对比设计.md](./02-模块开发设计/00-Phase0-工程基线清理与PDF解析对比设计.md)
- [00-PDF解析引擎实测对比报告.md](./02-模块开发设计/00-PDF解析引擎实测对比报告.md)
- [01-Phase1-独立文档解析组件docparser设计.md](./02-模块开发设计/01-Phase1-独立文档解析组件docparser设计.md)
- [02-Phase2-多知识库管理与异步增量入库流水线设计.md](./02-模块开发设计/02-Phase2-多知识库管理与异步增量入库流水线设计.md)
- [03-Phase3-混合检索Rerank与RAG问答设计.md](./02-模块开发设计/03-Phase3-混合检索Rerank与RAG问答设计.md)
- [04-Phase4-GraphRAG构建与融合检索设计.md](./02-模块开发设计/04-Phase4-GraphRAG构建与融合检索设计.md)
- [05-Phase5-系统级验收与扩展预留设计.md](./02-模块开发设计/05-Phase5-系统级验收与扩展预留设计.md)
- [06-二期扩展接入规范.md](./02-模块开发设计/06-二期扩展接入规范.md)
- [07-二期-ReAct原生ToolCallingAgent设计.md](./02-模块开发设计/07-二期-ReAct原生ToolCallingAgent设计.md)
- [08-二期-AutoWiki知识维基引擎设计.md](./02-模块开发设计/08-二期-AutoWiki知识维基引擎设计.md)
- [09-二期-Connectors外部数据源同步设计.md](./02-模块开发设计/09-二期-Connectors外部数据源同步设计.md)
- [10-二期-Connectors云存储与定时调度设计.md](./02-模块开发设计/10-二期-Connectors云存储与定时调度设计.md)
- [11-二期-MCP服务与IM渠道接入设计.md](./02-模块开发设计/11-二期-MCP服务与IM渠道接入设计.md)
