# LVGL 时基检索排名修复

## 未修字形的重建对照

用 `backend.scripts.validate_table_repair --unchanged-control` 从原索引只读复制其他文档，用原 bundle 重建 LVGL，同样使用独立 SQLite 和 Milvus 集合。12,417 条子块逐条核对 SQL/Milvus 一致；新生成向量 0 条。第 51 页 `LV_TICK_CUSTOM_SYS_TIME_EXPR` 的代码块在原索引历史记录为 RRF 第 3，在未修字形的重建对照与修字形的隔离索引均为第 7。两份隔离索引中目标都仍是向量第 2、未进 BM25 候选。未修字形也能复现此现象，因此表格修复不是排名回退的必要条件；目前未进一步区分集合重建后的候选排序变化与运行间波动。

## 修复与验证

在父块扩展之前、通过 SQL 校验之后，若向量前两条有效候选不在 RRF Top K，则将缺席项补到 Top K 尾部，替换末尾非保护项。保留原始 RRF 分；不改索引、不额外召回，Top K 小于 3 不触发。此规则不绑定文件、页码、词或块类型。

| 同一批已召回候选 | 默认 RRF → 保护后时基题排名 | Hit@5 | Hit@10 | 最终上下文证据 |
|---|---:|---:|---:|---:|
| 未修字形重建 | 7 → 5 | 21 → 22 / 27 | 22 → 22 / 27 | 23 → 23 / 27 |
| 修字形重建 | 7 → 5 | 21 → 22 / 27 | 23 → 23 / 27 | 23 → 23 / 27 |

两套对照均没有原命中题跌出 Top 5/10，也没有上下文证据损失。修字形隔离库以真实 `hybrid_retrieve` 开启开关验证，返回第 51 页金标代码，排名第 5。19 项相关测试通过。两套集合分别发起真实召回，集合间绝对名次和计数不作因果归因；每套保护开关前后的结果使用同一份双路候选。本轮未测问答生成，不能把检索改善当作答案准确率改善。

默认保持关闭；试用设 `RETRIEVAL_DENSE_HEAD_PROTECTION_ENABLED=true` 后重启后端进程，无需重建索引。保留开关是因为固定题集较小，更大题集上可能挤掉关键词证据。本轮没有改动当前运行环境或现有索引。

[未修字形对照报告](<../pdf_analysis/acceptance/table_repair_run/multi_control_protection.json>) · [修字形隔离报告](<../pdf_analysis/acceptance/table_repair_run/multi_repaired_protection.json>)
