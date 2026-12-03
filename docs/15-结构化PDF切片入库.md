# 结构化 PDF 切片入库

## 入口与前置条件

此入口消费已经解析和核验的结构包，不改变普通 Web 上传/Celery 的 PDF 解析路径。目录须包含 `elements.json`、`code_continuity.json`、`tables.normalized.json`、`images.json` 与图片资源；不能用旧 `tables.json` 代替 normalized 版本。优先使用含 `pdf_sha256` 的结构包；本次旧结构包缺该字段，只校对 PDF 文件名及页数，须由操作者确认是同一原文件。入库时仍计算并校验实际 PDF 哈希。

PowerShell，在项目根目录从只读预演开始：

```powershell
$pdf = 'D:\Desktop\【正点原子】DNESP32S3开发板\LVGL开发指南-ESP32S3 LVGL移植教程.pdf'
$py = '.\.venv\Scripts\python.exe'
& $py -m backend.scripts.ingest_structured_pdf --pdf $pdf --bundle pdf_analysis/out
```

确认环境连接的是目标 SQL、Milvus、Embedding 服务，备份数据库并优先验证测试环境后再执行（服务切换到新版代码前先完成 SQL 迁移）：

```powershell
& $py -m alembic upgrade head
& $py -m backend.scripts.ingest_structured_pdf --pdf $pdf --bundle pdf_analysis/out --write
```

默认规则为 `structured-v2`，`--child-budget 512`。CLI 预算单位是保守的 UTF-8 字节估算，不是模型 token；Python 调用支持注入模型计数器。v2 的 `--overlap` 控制同节父窗口共享的原子数（默认 1，设为 0 可关闭），不会重复写入子块。在同一版本、参数和输入下重跑可复用块 ID 与索引断点。改规则或替换原入库结果必须显式使用 `--write --replace`；重建期间旧版本不保证可用。没有自动切换或不间断升级承诺。

回退切块需显式指定 `--rule-version structured-v1 --write --replace`。v1 的 `--overlap` 单位仍为正文字符，默认 0。服务代码仍在使用 v2 ORM 时不要撤销数据库迁移；仅回退切块不需要降级表结构。

## 结构与验收

- 先合并已核验的代码与表格续页，再建立章节、图注、引导与回指等关系，最后分块。父窗口保留正文与来源；只对子块生成向量并写 Milvus。
- 子块带章节路径、原子 ID、字符区间和证据页。表格优先按行组，代码优先按声明或语句；超长单位继续分段，不只索引引用或丢弃中段。
- 图片资产按内容哈希写入 `upload_path/structured-assets`。可检索文本来自已解析文字和可信图题，本轮不做 OCR，也不提供图片公开路由或自动回收。仅有图注与版面证据的图不等同于已经识图。
- 索引一致性通过后文档才标记 `ready`；检索回填 SQL 时核对状态及子父关系。上下文预算放不下结构化父块时优先采用完整命中子块，不从父窗口开头硬截断。v2 可按高置信关系补回关联证据，设 `RETRIEVAL_RELATION_EXPANSION_ENABLED=false` 可关闭。
- 31 页 LVGL 样本：v1 为 284 父块 / 296 子块，v2 为 48 父窗口 / 278 子块，13 个窗口复用前窗的一个原子但不重复索引。14 项按类型和页码核对的词项探针由 10 项覆盖增至 14 项，新增 4 项均为代码词项。T06 仍是跨第 25–26 页的 23 行逻辑表；第 25 页的旋转示意图由图注和已有版面文字定位，无图片资产或视觉识别结果。
- 离线词项与页码覆盖比较：`python -m backend.scripts.eval_chunk_v2 --pdf <源PDF> --bundle pdf_analysis/out`。这不是 Embedding、Milvus 或回答质量评分。
- 核心回归入口：`python -m pytest -q --ignore=tests/pdfchain tests`。若 Windows 系统临时目录权限异常，可加 `--basetemp=.pytest_cache/structured-v2-tests`。需要原始 LVGL PDF 与本地产物才能执行真实样本用例。测试使用 SQLite、模拟 Embedding/Milvus，不等同于线上验证。
