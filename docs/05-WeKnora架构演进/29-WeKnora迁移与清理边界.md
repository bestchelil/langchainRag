# WeKnora 迁移与工程清理边界

## 本轮决定

- 继续改造现有 langchainRag，不另建项目。
- 保留现有 FastAPI、SQLAlchemy/MySQL、Milvus、Celery 和自有前端。
- 用户确认 WeKnora 使用默认/内置 builtin 解析引擎；DeepSeek V4 Flash 用作用户已测试可用的多模态模型。模型名称与 parser_engine 是两个不同配置，不能互填。
- 上游参考源码位于 D:/Desktop/DemoProject/WeKnora，审查基线 commit 为 7d064bc3a259f87634840199f565ec4dd644ba1e。运行中的 docreader 版本尚未验证。

## 第一批已清理

删除 examples 下五个独立 Python 学习示例及其 README，并同步主 README 的目录说明、Ruff 排除项。它们不参与运行链路，定向源码检索未发现业务或测试导入。未清理生成的 pyc 缓存目录。

不以未跟踪、默认关闭或没有 API 直接引用作为删除依据。

## 当前保留及原因

| 范围 | 保留原因 |
| --- | --- |
| backend/app/api、core、security、db | HTTP、权限、任务、数据基础设施 |
| backend/app/services 的入库/分块/检索/问答模块 | 主流程依赖，迁移解析前不得移除 |
| query_gate、query_expansion、multi_query | 被问答或检索模块导入，配置关闭不等于无依赖 |
| structured_bundle、structured_chunker、structured_chunker_v2、pdf_document_model、structured_ingest | 已有结构化入库与来源定位能力，可复用到 Wiki 证据层 |
| backend/pdfchain、pdfchain_adapter | processor 存在真实可选调用分支；WeKnora 尚未替代并验收 |
| backend/scripts 的维护、评测和验收脚本 | 存在部署说明、脚本间引用和测试引用；逐项迁移后再淘汰 |
| pdf_analysis/scripts/build_structured_bundle.py | 被自动测试直接导入 |
| pdf_analysis/out、pdf_analysis/acceptance | 含样本、金标和基线；部分测试依赖，删除可能导致静默 skip |
| backend/data、backend/output | 上传资料、解析产物或模型生成结果，不按缓存批量删除 |
| migrations、tests、docs | 迁移历史、行为基线、学习和复验记录 |
| frontend | 用户自建前端的现有基础，不因新方向整体推倒 |

本轮没有改动已有数据库、Milvus collection、文件资料和 .env；没有回滚原有未提交修改。引用检索曾回显部分 JSON 数据匹配行，但没有据此删除数据。

## 后续解析接入

推荐先独立运行原 docreader，通过固定版本 proto 接入，避免把它的重解析依赖直接并入业务 API 环境。

1. 确认 docreader 服务地址、传输方式和运行版本，不读取或复制密钥到文档。
2. 用 ListEngines 验证 builtin 能力；ReadStream 获取 Markdown、图片、metadata、source_blocks。
3. 通过独立适配层保存解析原产物及 parser 配置指纹；不要直接覆盖现有分块。
4. 实现图片存储、Markdown 引用替换及来源定位重映射。
5. 单独接入用户已验证的多模态模型完成必要 OCR/图片描述，不把图片链接当作识别出的正文。
6. 与现有解析器比较普通 PDF、扫描 PDF、表格、图文、长文档，验证后才切换默认入口。

source_blocks 的 start/end 是 Unicode code point 偏移，end exclusive；PDF bbox 是左上原点的归一化坐标。现有 DocumentChunk.bbox 注释为 pt 坐标，必须显式转换或采用结构化来源字段，不能原值混用。重写表格或图片 URL 后也必须维护偏移映射。

## Wiki 最小迁移目标

先实现：已入库分块 → 候选实体/概念 → 真实分块引用 → 文档摘要 → 跨文档主题聚合 → 页面/链接/版本。

- 复用现有分块 ID 和 MySQL，新增 Wiki 页面、证据关联、链接、版本及任务状态模型，不引入另一套主数据库。
- 第一版手动触发，保留失败状态、有限重试、幂等及来源失效处理。
- 不直接照搬上游所有 Agent 工具、目录规划、高并发调度和图谱 UI。
- 上游当前候选提取/摘要有 32768 字符截断，不能把它照搬成“长文档完整覆盖”。
- 页面级 chunk_refs 不等同于逐句证据对齐；UI 不应承诺超过实际数据粒度的引用能力。
- 人工编辑后的自动更新策略需要明确；建议生成待审核版本，避免静默覆盖。

## 验证与淘汰条件

先检查解析完整性，再检查分块、向量生成/索引写入、检索召回及最终生成。只有新实现通过同一批回归样本，才能删除旧解析分支及对应依赖；删除时同步测试、配置、文档与锁文件。

本轮定向回归：

```bash
.venv/Scripts/python.exe -m pytest tests/test_chunker.py tests/test_process_document.py tests/test_retrieval_service.py tests/test_ask_api.py -q
```

结果：22 passed。本轮未执行全量测试、真实解析服务调用或多模态模型调用。

## 解析契约实现进展

已新增 `backend/app/services/weknora_reader.py`：统一 Markdown、图片及来源定位结果，校验 ReadStream 元数据帧顺序、服务错误、来源偏移/JSON、空产物及图片载荷。传输异常原样传播，不能把中断的流发布为成功。`image_count` 按上游 best-effort 提示处理，不作为精确完整性依据。

对应 `tests/test_weknora_reader.py` 覆盖 Unicode（含 emoji）偏移、图片字节、非法响应、断流及图片页文档。新增契约测试和既有定向回归合计 35 passed；两个新增文件 Ruff 校验通过。

响应边界完成时尚未接通 gRPC transport、生成 protobuf 客户端或接入正式入库；未切换默认解析器，也未实现 OCR/VLM 和 Wiki。后续必须补真实协议集成测试与样本对照，不能把 mock 响应测试当成解析效果验收。

## 原始产物快照

新增 `backend/app/services/parse_artifacts.py`，按随机 run ID 创建独立目录，保存未经改写的 Markdown、图片字节、来源偏移和校验和。上游 filename 只写入清单，不用作本地路径；storage_key 只记录、不自动下载，避免引入任意远程请求。完成清单先写 pending 文件，再同目录 rename 发布；失败目录不视为成功产物。该功能暂未连接真实文档任务。

`tests/test_parse_artifacts.py` 覆盖路径穿越文件名、原文/来源保留、图片字节校验、重复运行不覆盖、远程图片不下载。首次执行受系统 pytest 临时目录 WinError 5 影响，两个测试在 fixture setup 阶段失败，并非业务断言失败。未修改系统目录权限，改用新的工作区临时目录后，两组新增测试合计 15 passed，Ruff 通过：

```bash
.venv/Scripts/python.exe -m pytest tests/test_parse_artifacts.py tests/test_weknora_reader.py --basetemp=.pytest_tmp/weknora-artifacts-round2 -q
```

合并新增与原有定向回归，使用新的工作区 basetemp 后结果为 37 passed。

## gRPC 传输与独立命令

新增 `backend/app/services/weknora_grpc.py` 和 `backend/scripts/parse_weknora.py`，以可信上游目录中的 `docreader_pb2.py` 作为协议源，通过标准 gRPC ReadStream 传输；不依赖上游完整 parser 包，也不把外部目录加入全局 sys.path。依赖已声明并锁定 grpcio/protobuf。

命令需要显式指定 source、--address、--proto-dir、--output；--proto-dir 会执行本地生成的 Python 模块，只能指向可信源码，不得由上传请求提供。默认 builtin，文件默认上限 50 MiB，超时默认 1800 秒；认证 token 从 DOCREADER_AUTH_TOKEN 环境变量读取且要求 TLS。尚未支持自定义 CA 或旧服务 unary 回退；不满足条件时明确失败。

运行方式：`python -m backend.scripts.parse_weknora --help`。不要把服务默认端口当作已验证的部署地址。

`tests/test_weknora_grpc.py` 在本机 ephemeral port 启动测试服务，用上游真实生成协议验证请求序列化、builtin 配置、中文/emoji、图片响应及拒绝明文 token。缺少上游协议目录时该集成测试显式 skip；当前本机实际执行通过，没有 skip。测试服务不等同于运行中的 WeKnora 实例。

新增与既有定向回归合计 39 passed。尚未调用真实 docreader 或模型，尚未接正式入库。

## 原文来源映射

新增 `backend/app/services/parse_sources.py`：`locate_slice` 根据未经修改 Markdown 的 code point 半开区间返回原文片段及所有相交的来源，跨页保留多个 locator，不凭空补页码。`image_reference_map` 仅按 exact original_ref 匹配图片，相同 basename 不合并；同引用指向不同载荷时拒绝，避免静默错图。产物 manifest 已记录引用到图片序号的映射。

新增测试覆盖 emoji、跨页、边界不相交、无定位、图片同名和歧义；合并回归 43 passed，新增模块 Ruff 通过。目前故意不重写原始 Markdown 图片 URL，避免使来源偏移失效。还需实现可供前端访问的图片路由、转换后的偏移映射、正式入库、多模态和 Wiki；尚未替代旧解析器。

## Wiki 证据边界最小实现

新增 `backend/app/services/wiki_evidence.py`：候选实体/概念必须引用已提供的真实 chunk ID，证据必须属于同一知识库且非空；未知引用、跨库证据、冲突 chunk ID 一律报错。仅按大小写/空白规范化归并同标题候选，并合并证据，不宣称语义实体消歧已实现。调用者仍须先执行文档级权限过滤，知识库检查不能替代授权。

对应 9 项测试覆盖候选归并、证据去重和非法引用拒绝；与解析及原有定向回归合计 52 passed，修复两处超长行后 Ruff 通过。该模块尚未接模型、数据库、API 或前端，不代表 Wiki 产品闭环完成。

## Wiki 持久化基础

新增 `backend/db/wiki_models.py` 的 WikiPage/WikiRevision，及 `backend/app/services/wiki_store.py` 的版本条件更新：调用者负责权限和事务提交，历史快照保留正文和证据；版本不匹配拒绝写入，无变化不新增版本。此处的 knowledge_base_id 是未来知识库隔离键，现有文档表尚未建立知识库归属关系，不得假装已完成权限闭环。

新增迁移 d4e5f6a7b8c9，父版本 a7b8c9d0e1f2；只新增 wiki_page/wiki_revision，未运行生产升级。Alembic metadata 注册 Wiki 模型。SQLite 独立库验证迁移 upgrade/downgrade 成功；更新、旧版本冲突、无变化、跨库拒绝、外层 rollback 行为通过测试。最初 begin_nested 在 SQLite legacy transaction 行为下导致 rollback 测试失败，已移除内部 savepoint，由调用者完整提交或回滚整个事务。

当前 Wiki 相关测试 14 passed（含迁移），此前合并回归 56 passed（未计随后新增迁移测试）。仍未调用真实模型、执行部署数据库迁移或形成页面 API/前端。

## Wiki 草稿生成闭环（独立命令）

新增 `backend/app/services/wiki_generate.py`：注入异步模型调用，执行严格 JSON 候选提取 → 真实证据校验/归并 → 主题 Markdown 草稿。非法字段、杜撰引用、空草稿失败；超过输入预算直接拒绝，暂不截断。有效 chunk ID 只证明引用存在，不证明模型正文逐句被证据支持，必须审核。

新增 `backend/scripts/generate_wiki_drafts.py`，复用现有 create_model/invoke_text（temperature=0.1、max_tokens=8000），从操作员提供且已授权的证据 JSON 导出待审核草稿及 manifest，不查询数据库、不发布页面、不改 Milvus。运行会消耗模型额度，本轮仅执行 --help 及替身模型测试，未真实调用模型。

证据 JSON 每项要求 chunk_id、document_id、knowledge_base_id、content；这是显式输入契约，不是已实现的数据库知识库权限映射。标题不作为文件路径，生成文件使用 draft-NNNN.md，manifest 标记 needs_review。当前尚无任务重试、断点续做、跨批次主题归并或自动发布。

新增草稿生成与命令导出测试后，合并定向回归 66 passed，新增代码 Ruff 通过。正式解析入库、多模态、Wiki API/前端及真实样本验收仍待完成。

## 可选多模态识别

新增 `backend/app/services/parse_vision.py`，将 docreader 图片字节转换为 OpenAI 兼容 image_url data URI，复用配置中的模型；解析命令显式加 --vision 才调用模型。默认最多 20 张、每张 10 MiB，支持 PNG/JPEG/WebP；所有载荷预检通过才开始调用，不自动下载 storage_key。识别结果单独写 vision.json，标记 needs_review，不改原文或偏移，也不自动索引。部分调用失败不会发布完整 vision 清单，但此前已成功的模型请求仍可能计费。

当前仅替身模型验证消息结构、预算、远程载荷拒绝及空结果失败，没有验证真实服务是否接受图片或识别质量。合并定向回归 71 passed，新增代码 Ruff 通过。随后新增命令层 HumanMessage 集成测试，多模态相关 6 项通过（未计入此前 71 项合并结果）。多模态输出接分块、正式入库和 Wiki API/前端仍未完成。

## 综合回归与未完成边界

首次全量测试在 collection 阶段遇到 8 个错误：旧 pdfchain 模块顶层导入 unstructured.partition.pdf，间接要求当前环境没有的 pdfminer。将 backend/pdfchain/parser/pdf_parser.py 的 partition_pdf 改为实际调用时惰性导入，保留同名入口以兼容已有调用/测试；只校验文件或使用表格后处理不再要求整套 PDF 推理依赖。真正调用该可选解析器仍须安装完整 PDF 依赖，本轮没有声称修复或验证该重解析运行环境。

完整测试结果：399 passed、7 skipped、9 subtests passed、1 warning。跳过包括 Windows 权限语义测试、4 个缺少 OpenCV 等依赖的表格 OCR 测试及 2 个缺少原始 LVGL PDF 的结构化入库测试。warning 为现有 fitz API 弃用提示。没有为让测试通过而删除样本测试或扩大 skip。新增模块及测试 Ruff 通过，git diff --check 通过。

仍未完成的集成事项（不能把独立模块当成上线闭环）：

1. 运行实例的 docreader 地址、TLS/认证及版本核对，并用用户批准的真实样本对照 builtin 输出。
2. 正式入库入口选择、解析配置指纹、图片可访问路由、来源映射和多模态文本入索引。
3. 现有文档与知识库的归属/授权模型；在明确映射前不开放任意知识库参数的 Wiki API。
4. Wiki 草稿落库、审核/发布、页面链接、更新撤回、任务恢复和前端。
5. 真实模型/扫描件/表格/长文档验收，通过后再删除旧解析路径及其依赖。

本轮没有启动/替换服务器、执行生产迁移、改动真实文档或 collection，也没有提交 git；原有未提交修改保持原状。

## 首份真实解析验收（用户确认仅解析）

用户后续确认 Docker 已启动、先只解析不调用模型、后续新建测试知识库且不迁移存量数据。指定输入目录 D:/Desktop/【正点原子】DNESP32S3开发板，输出放桌面，不需要全部解析。

只读 docker ps 显示 WeKnora-docreader-dev 健康，宿主机映射 50051。通过 127.0.0.1:50051 的 GetInfo/ListEngines 验证运行实例为 0.9.1 / 71c32af，builtin 可用；与之前本地源码基线不同。没有读取容器环境变量或密钥，没有启停容器。

选择最小的 DNESP32S3 V1.0 硬件参考手册.pdf（24 页，2,884,966 bytes）执行一次 builtin ReadStream，其余 Arduino 278 页、IDF 640 页、Micropython 294 页未解析。结果保存于 D:/Desktop/WeKnora解析验收/e5bc874919d7434cb8e1f410a7ebf706：Markdown 23,937 字符、29 张图片、348 个来源区间；来源页码覆盖 1–24，原文和图片 SHA-256 校验通过。未调用 --vision、未调用模型、未写数据库/索引。

新增 preview_weknora_artifact 命令在独立 preview 目录复制图片并改写预览链接，原始 document.md 保持不变。29 个图片引用已替换，preview/preview.md 可以直接查看；preview/validation.json 记录检查结果。预览偏移不再等于原始来源偏移，不能直接用于引用定位。页码全覆盖不代表文字、表格、阅读顺序完整；原文开头仍有页眉、页脚和目录噪声，复杂表格需人工对照。

新增预览隔离/损坏产物拒绝测试，与快照和 gRPC 测试共 6 passed，Ruff 通过。此次桌面广域 PDF glob 曾遇到其他项目 .pytest_cache 权限拒绝，已停止该搜索并改为只查用户指定资料目录，没有更改权限。

尚未创建真实测试知识库；须先落实知识库归属与迁移方案，不能把本次纯文件解析当成入库完成。后续仅在用户另行同意后调用模型。

## 表格抽查与获准的引擎对比

对照 PDF 物理第8、11、12页，builtin IO表列结构展平，多资源 IO8 行和跨页 IO46 说明易错配；并发现 IO2 的原 PDF 本身写有可疑信号说明，未擅自纠正。页图、页级文本和报告保存在首个 run 的 audit 目录。自动页筛选误命中目录页（物理第4页），不作为表格结论证据。

经询问，用户明确选择先比较 opendataloader，不调用模型。客户端/CLI新增显式 engine 参数，默认仍 builtin；同一24页手册第二次解析保存至桌面 WeKnora解析验收/d6d6cf3ba49f48a090b34a4e4ee2204c。结果22961字符、53图、0 source_blocks，预览29个正文图片引用替换。IO表成为6列表格，IO8同行结构改善；IO46续说明仍分成下一张表的孤立首行，跨页问题没有解决。无 source_blocks 时不能编造页码/bbox。

完整比较报告为桌面 WeKnora解析验收/引擎对比结论.md。建议暂不全局切换，保留 builtin 可追溯原文与 opendataloader 表格增强候选，未经对齐不能直接拼接入库；该双产物融合只是建议，尚未实施。gRPC engine 选择与 preview 测试5项通过，变更模块Ruff通过。未调用模型、未迁移存量数据、未改索引。

用户进一步确认“保留双产物，先做对齐验证”。新增 table_alignment 模块和 align_weknora_tables 命令，仅用至少两个技术标识符在 builtin 来源页中的共同出现产生页级候选，不复制 bbox，不声称行/单元格已正确对齐。同页唯一匹配也只是 candidate；多页为 ambiguous，无标识符或未匹配为 unresolved。当前策略有意保守，不能替代通用表格识别或真实标注。

在两份快照上得到114行检查记录：28 candidate、2 ambiguous、84 unresolved（包含表头和非技术标识符行，不是114条数据行的准确率统计）。结果保存桌面 WeKnora解析验收/table-alignment-candidates.json。单元测试3项通过，新增模块Ruff通过；两份原始结果未改，未融合入库。引擎选择、预览及对齐变更后全量回归405 passed、7 skipped、9 subtests passed，仍有既有 fitz 弃用warning；跳过原因与此前一致。

跨页续行审查：新增 `backend/app/services/table_continuation_review.py`，仅识别两张相邻表格边界上、列数一致且续行前列为空的可疑续行，结果一律标为 needs_review；不改写表格、不证明两表相邻属于同一页，带转义管道的行不处理。在本次样本检测到一项：OpenDataLoader 原文第352行 IO46 与第355行“音频的 SCK 信号”；人工对照源 PDF 物理第11、12页确认该例确实续行。该样本识别成功不意味着泛化准确率已验证。新增结果保存桌面 `WeKnora解析验收/table-alignment-review-v2.json`；原始解析及旧报告未覆盖。续行、对齐、gRPC定向测试10项通过，Ruff通过。对齐命令现额外校验两份快照 Markdown 摘要；首次测试暴露 Windows 写入 CRLF 与文本模式读取归一化的差异，已按现有快照预览一致的文本读取校验方式修正，相关定向测试 11 项通过。该校验验证当前约定的文本内容，不能宣称对换行字节的篡改具有检测能力。

## 独立测试知识库基础

用户确认第一版测试知识库仅管理员可读写。新增 knowledge_base 与 knowledge_source 两张独立表及 Alembic 增量迁移 e6f7a8b9c0d1，父版本 d4e5f6a7b8c9；旧 technical_document 不迁移、不添加归属、不修改旧共享检索。knowledge_source 目前仅是带知识库外键的来源归属结构，尚未提供写入接口或与 parser 产物接线。

新增 /api/knowledge-bases 的创建、列表元数据接口，均使用现有 require_role(Role.admin)；上传者及查看者读写均返回403。此隔离只覆盖新知识库元数据接口；不能将其理解为旧文档、检索、向量索引已具备知识库隔离。未建立任何实际测试知识库或执行生产数据库迁移；启用新 API 前需要先按既定部署流程执行迁移。

SQLite独立测试验证管理员创建/列表、非管理员拒绝、空名称、迁移升级/降级、现有问答API回归，共11项通过；新增模块 Ruff通过，迁移链唯一 head 为 e6f7a8b9c0d1。未调用模型，也没有修改数据库或索引。下一步须实现管理员限定来源导入、独立检索过滤、权限测试，再逐步连入Wiki；不能把新样本写入旧共享 documents 接口。

## 隔离导入前快照核验

新增 knowledge_isolation.validate_snapshot：仅接受服务端可信根目录下的32位小写十六进制 run ID，不接收客户端任意路径；检查清单、正文大小、直接符号链接、schema和文本摘要。对已批准的真实 builtin 快照只读验证通过（23937字符）。未实现导入 API、持久化副本或索引；读取与链接检查非原子，不能单凭此函数抵御并发目录替换或恶意本地用户。摘要不验证源 PDF 身份、图片和来源区间，也不证明真实性，后续导入须补齐。新增内部 `knowledge_source_import.register_source`，以事务写入知识库来源元数据，限制文件名、源文件 SHA-256 和快照 ID，利用唯一约束防重复；调用者负责鉴权、核对来源与提交/回滚。仅实现元数据登记，当前不连接 API，不会复制快照、生成分块或修改现有索引。由于历史 manifest 不含可信源文件哈希，不能凭此声称证明 PDF 与快照关联；目录替换竞争、真实 JWT 鉴权、并发重复及数据一致性仍需解决。快照校验、元数据登记和管理员权限相关测试 12 passed，1 项符号链接测试因 Windows 权限不足跳过，Ruff通过；未调用模型或修改真实数据库。

## 来源字节摘要绑定

新 gRPC 调用在同一次读取的内存字节上计算 SHA-256，该字节同时作为请求的 file_content；成功后将摘要写入快照 manifest 的 source_sha256。来源登记要求外部独立测得的源文件摘要与快照字段一致，否则拒绝。旧快照仍可读取，但无来源摘要时不得登记；桌面现有两份真实快照属于旧格式，不得事后凭文件名补写摘要冒充来源证明。

这只是完整性关联，不是签名或可信证明：仍须确保快照目录、源文件、客户端和服务可信，并在导入时独立计算源文件摘要。gRPC测试验证服务收到的字节摘要、解析后源文件变化不影响快照摘要，旧格式和无效摘要以及不匹配登记被拒绝。相关测试 15 passed、1 skipped（Windows 无符号链接创建权限），Ruff通过；未调用模型、重新解析或执行数据库迁移。

随后增加快照身份绑定：validate_snapshot 返回其 run_id，register_source 要求传入 ID 与校验对象一致，拒绝把另一份快照的 ID 与校验结果拼接。相关测试 13 passed、1 skipped，Ruff通过。ID 绑定仍不能防止受控目录被恶意本地进程在校验后替换，也不是可公开导入 API 的完整安全边界。

## 隔离分块基础（未接 API）

新增 knowledge_chunk 表及 f7a8b9c0d1e2 迁移，外键关联 knowledge_source，绝不写旧 document_chunk 或 Milvus。knowledge_chunks.py 通过 KB+source 查询限制读取，校验快照ID、源哈希和 Markdown 摘要后，以 Unicode 字符定长切片保留 start/end；这不是语义切块，不能保证表格行完整。为避免错误定位，当前 manifest 的 locator 未有独立完整性绑定，因此即使传入来源区间也不保存 locator，不能宣称可追溯页码。独立 SQLite 验证跨库拒绝、重复、回滚及迁移升降级；相关8项通过、Ruff通过。未运行 MySQL 迁移、模型或真实索引。

安全边界：ValidatedSnapshot 与 ParsedDocument 均为内存数据对象，构造调用方必须可信；摘要未提供签名/不可变存储保证，图片和定位仍未绑定。此服务尚未接任何 HTTP 路由、上传、向量检索或正式知识库导入，待原子受控存储和完整性校验后才可连接。

新增内部 `knowledge_ingest.ingest_validated_snapshot` 将来源登记与独立文本分块放入同一个调用方事务；函数本身不提交、不鉴权，发生异常后调用者必须回滚整个事务。SQLite测试覆盖成功时旧文档/旧分块表不受影响、分块失败后回滚来源、来源摘要不匹配拒绝，共8项相关测试通过；不代表真实 Milvus 隔离已验证。该原型仍未完成可信受控快照存储、原子读取、来源真实性和 HTTP 鉴权，不可作为公开导入接口直接使用。

后续回归发现分块函数原来虽然不保存 locators，却仍通过 locate_slice 解析未绑定的定位元数据，可能因为无效 JSON 中途失败。现改为直接切校验对象正文，不解析或保存来源坐标，并增加恶意 locator 测试。全量测试 428 passed、8 skipped、9 subtests passed、1 warning；跳过包含 4 项缺少 OCR 依赖、2 项原始 LVGL PDF 缺失、1 项 Windows 权限测试、1 项无法创建符号链接。全量测试包含 mock API，不代表已完成真实知识库隔离的端到端验收。

## 管理员来源与分块只读接口

新增 `GET /api/knowledge-bases/{knowledge_base_id}/sources` 与 `GET /api/knowledge-bases/{knowledge_base_id}/sources/{source_id}/chunks`：均要求 admin，分页最多100，分块先验证 source 与 KB 归属，不返回文件路径、源哈希或未经完整性绑定的 locators。当前所有管理员都可访问所有测试知识库，created_by 并非所有者隔离；用户只确认管理员可访问，未确认管理员之间需要隔离，后续产品化需明确多租户语义。

SQLite/依赖替身测试覆盖非管理员403、跨库404、字段和分页上限；真实应用路由无认证访问返回401。27项相关测试通过、Ruff通过。没有执行生产迁移、创建真实知识库、导入文档或写入索引；未验证真实 JWT 过期/禁用用户在新接口的完整链路及真实数据库并发。

新增 `GET /api/knowledge-bases/{knowledge_base_id}/search-literal`，仅管理员可访问，仅对独立 knowledge_chunk 进行 SQL 字面子串匹配，不连接模型、Milvus、旧共享检索或现有问答；自动转义 SQL LIKE 的 % 和 _，返回数量上限50。SQLite/替身测试覆盖跨库、通配符作为字面字符、空查询、无权限和未知知识库；相关定向回归29 passed（后续修正格式后子集23 passed），Ruff通过。字面查询使用数据库 LIKE，大小写行为由数据库配置决定；没有索引优化，不能视为生产全文、BM25、向量或语义检索。未测试真实 MySQL 方言、执行迁移或导入数据。

新增 `wiki_evidence_repository.load_source_evidence`，按知识库与来源读取独立分块，超出上限报错而非静默截断；调用方负责鉴权和后续删除状态检查。它不调用模型或旧检索。新增隔离管线集成测试以模拟快照覆盖：保存→验证→事务登记/分块→管理员查询→viewer拒绝及失败回滚，检查旧 document/chunk 表无行；依赖替身和 SQLite，不代表实际认证、MySQL或Milvus端到端隔离。新增证据读取和模拟管线相关13项测试通过，Ruff通过。

新增 `wiki_source_drafts.generate_source_drafts` 将知识库+来源范围内的独立分块接入现有 Wiki 候选与草稿流程；调用者必须负责授权和模型费用许可，函数不落库、不发布。SQLite和模型替身测试验证证据ID传递与跨库调用不触发模型；相关11项通过，Ruff通过。本轮全量测试440 passed、8 skipped、9 subtests passed、1个已有 fitz 弃用警告。真实文档导入、模型、MySQL/Milvus隔离及前端真实联调仍未验收。

## 并行整合进展

管理员隔离来源 API 新增 UTF-8 .txt 上传，最大2 MiB；在数据库事务内写独立来源及定长块，不保留原始文件或产物快照，不调用模型或旧向量索引。应用读取限制不能代替反向代理 multipart 请求体限额；不支持 PDF/DOCX，不是 WeKnora 接入完成。

新增管理员 Wiki 页面审核列表、详情、版本条件编辑 API，挂入主应用；验证每条来源块在目标库且非空，引用失效时拒绝；当前模型不具备草稿/发布状态，也没有生成草稿落库入口，不能称为发布流程。管理员可查看所有库，并发删除证据与审核存在竞态风险。

新增管理员知识库前端，可查看库、来源、块、字面搜索；此前合并后后端全量450 passed、8 skipped、9 subtests passed。

## PDF 原型与 Wiki 生成 API（后续更新）

管理员 PDF 导入使用服务端配置的 builtin gRPC，默认关闭，输出仅文本定长切片；不保留源文件/图片/定位，不调用 OCR/VLM，不写共享向量索引。鉴权使用短会话并在解析前关闭；解析不占用 DB 连接，写入时在单个工作线程内创建/提交/关闭独立 session。已增加线程和连接归还测试。上游响应限制正文、图片和来源区间数量/大小；metadata 大小与请求并发尚需限制，单条帧仍受 gRPC 接收上限约束。反向代理/ASGI 应配置 multipart 总请求体限额，应用读取限制不能替代它；明文仅适合可信隔离网络，生产应启用 TLS。

Wiki `/generate` 仅管理员且要求请求显式 confirm_model_costs=true，来源限定 KB，生成后重新校验证据并保存审核页面；无真正发布状态、删除竞争防护、异步队列及逐句证据，不代表自动审核完成。用户此前明确仅允许解析，因此未调用真实模型。前端新增创建库与 TXT/PDF 上传（PDF默认关闭），构建及既有9项前端测试通过；尚无 Wiki 生成/审核界面和浏览器真实联调。合并定向回归39 passed，使用模拟解析器与 SQLite；未执行生产迁移、调用模型或修改存量索引。

Wiki 生成的证据读取后现在释放数据库事务，再等待模型，生成后重新查询证据并保存。连接池测试与证据在模型调用期间改变测试通过；当前并没有锁住证据到事务提交，仍不能保证并发删除竞争下强一致。

新增 `knowledge_vector.py` 为注入式隔离向量实验原型：查询强制传 KB filter，返回后用 SQL 复核归属、内容、score 与维度。5项 fake backend 测试通过。但不存在真实 backend 或 API，旧索引不受影响；不跟踪 embedding 模型版本，不清理失效向量，SQL 与外部 upsert 非原子，也没有状态/删除并发控制。严禁作为生产可用功能或接入真实 collection，后续必须先解决模型版本、生命周期、对账和用户权限。

向量原型已新增必填 embedding_model_id 并在写入、过滤、返回校验中使用，防止不同模型同维度时直接混用；模型ID仍由调用者提供，不能证明真实模型身份，upsert覆盖、陈旧向量和事务不一致等问题仍未解决。PDF 导入在解析后、写入事务内再次验证 token 和管理员角色；模拟解析期间降权会拒绝提交。此重验并不能解决最终检查与提交之间的严格撤权竞态；需明确并发策略并以真实数据库锁验证。相关定向测试27项通过，Ruff通过，未连接真实模型或数据库。

新增 `tests/test_real_admin_auth_integration.py` 用 SQLite 用户及真实 JWT（parser/model 仍为替身）验证 PDF 解析期间降权/禁用/删除、过期/伪造/无token 与 Wiki 审核权限。Wiki 审阅前端支持列表、详情、证据ID和版本控制编辑，变更未保存时切换需确认；不提供模型生成按钮，构建及既有前端验收9项通过，但未浏览器实测。向量审查结论：必须引入按KB/模型的 generation、写入完成后 CAS 发布及可重试清理，不能直接把现有 upsert 当原子重建。

## 会话续做：审阅与权限复核（2026-12-02）

Wiki 审阅界面补充离开路由、刷新或关闭页面的未保存提示，保存过程中禁止切库及路由离开；创建知识库的异步请求完成后重新检查草稿状态，详情加载期间禁用编辑输入，避免异步响应覆盖新修改。新增内存渲染器和模拟接口测试，不代表真实浏览器及真实后端联调。

PDF 导入首次认证记录用户 ID，解析结束后在写入事务中重新认证并核对 ID；解析期间删除管理员并创建同名管理员的测试由原来的 201 改为 401，且不写入来源或分块。此保护仅限同一次导入：认证已改为使用不可变用户 ID 作为 JWT `sub`，并要求 `sub_type=user_id`；旧用户名令牌会失效，用户需重新登录。同一次 PDF 导入仍会在解析后复核用户 ID。检查与提交之间的严格撤权竞态也仍未解决。

Wiki 列表先分页再检查证据；当前分页中任一页面证据失效时整个分页返回 409，详情和编辑也拒绝，尚无失效页诊断或修复入口。检查只确认引用格式、归属及内容非空，不保证证据语义支持正文或内容未变化。保持 fail-closed，后续如改为部分结果需明确响应契约、分页和安全诊断。

后端全量测试使用项目内临时目录：509 passed、8 skipped、9 subtests passed，1 个 fitz 弃用警告；跳过包括 Windows 权限、缺少 OCR 依赖、无法创建符号链接及缺失原始 LVGL PDF。首次使用系统默认 pytest 临时目录时因 WinError 5 导致 22 项 fixture 初始化错误；未更改系统权限。未调用真实模型或 docreader、执行生产迁移或修改真实索引。

## 隔离 Docker 小样本环境（2026-12-03）

本机已有的 `mysql8`、`redis`、`milvus-standalone` 和 WeKnora docreader 属于已有环境，不能直接当作本项目测试资源；其中历史 MySQL/collection 可能含业务验收数据。为本项目创建了独立容器：`langchainrag-mysql-test`（宿主端口 13306，数据库 `langchainrag_test`）和 `langchainrag-redis-test`（宿主端口 16379），数据目录位于 `E:/DockerStack/langchainrag-test/`。账号密码只在容器初始化环境中生成，未写入仓库或文档。

隔离 MySQL 已执行 Alembic `upgrade head`，版本为 `f7a8b9c0d1e2`，三张知识库表存在；创建知识库、来源和分块后读取并清理的冒烟验证通过。Redis `PING` 返回 `PONG`。本次没有复用旧 MySQL、旧 Redis 或旧 Milvus collection，也没有接入真实模型。新增隔离 Milvus 测试栈 `langchainrag-milvus-test`（宿主端口 29530/29091），使用 `E:/DockerStack/langchainrag-test/milvus-compose.yml`，包含独立 etcd、MinIO 和数据目录。健康端点返回 `OK`，PyMilvus 连接版本为 3.0.2。已临时创建专用 smoke collection，写入两个知识库的 3 维测试向量，使用 `knowledge_base_id` 与 `embedding_model_id` 双过滤检索仅返回目标库记录，随后释放并删除 collection；旧 collection 未修改。现有 docreader 容器虽健康，但尚未把 PDF 写入本项目数据库。

阶段二补充：新增 `backend/app/services/isolated_milvus.py`，要求调用方显式传入 URI、collection 和维度；缺失 collection 直接失败，不回退旧 collection。过滤表达式仅由服务端固定字段生成，必须同时包含 `knowledge_base_id` 和 `embedding_model_id`。`knowledge_vector.py` 的 Milvus 主键改为 KB、模型 ID 和 chunk ID 的 SHA-256 复合派生值，避免同一 chunk 使用不同模型时互相覆盖。适配器与向量协议测试 27 项通过，Ruff 通过。

在隔离 MySQL `13306` 与隔离 Milvus `29530` 上完成一次端到端合成数据验证：随机创建两个 KB、来源和分块，使用 fake 3 维 embedding，通过真实适配器索引和检索，两个 KB 分别只返回自己的 chunk；随后删除临时 collection 和全部 SQL 测试记录。未调用真实 embedding/chat 模型。

用户提供 SiliconFlow OpenAI-compatible embedding 配置（`https://api.siliconflow.cn/v1`、`BAAI/bge-m3`、1024维），已仅发送一条合成测试文本确认返回 1024 维向量。随后在隔离 MySQL 与 Milvus 上使用两份合成文本完成远程 embedding → `knowledge_vector` → `isolated_milvus` → 双 KB 检索闭环，两个 KB 各自只返回自己的 chunk；临时 collection 和 SQL 测试数据已清理。未发送真实项目文档，未调用 chat 模型。
