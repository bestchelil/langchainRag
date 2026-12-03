# Multi-Query 扩充+融合 离线评测（42 正例 needle 级）

## 背景

用户实测确认「澄清门控」（意图识别 + 多轮澄清询问）方向失败：

> 意图识别效果差反而会让检索的时候返回幻觉，后面就是让提问者自己选择带候选的问题，
> 然后会经过多次的询问，没有做收紧的工作。

结论：**窄化（意图分类）+ 多轮询问**是错的。转而验证「**扩充 + 融合**」：
不猜意图、不做多轮，而是并行多路扩充后按相关性融合收紧。

## 设计

- 原 query 保留（权重 1.0）+ LLM 生成 K=3 个「检索改写查询」（权重 0.5）。
- 每路 dense + sparse → **加权 RRF 融合**（`rrf_fuse_weighted`：权重越大 k=base_k/weight 越小、贡献越大；同一块多路命中 rrf_score 叠加）。
- 改写只是「检索探针」，不参与答案内容；原 query 权重更高，最坏不劣于单路基线。

## 方法

- 评测集：`pdf_analysis/acceptance/full_gold.json`（42 正例，needle 级匹配，norm=NFKC+casefold+strip 空白、table 去 ` | `）。
- 模型：改写用 CPA 网关 `deepseek-v4.1-flash`（推理模型，批量 JSON 数组的数组抑制 reasoning，3 题/批，max_tokens=16000）。
- 环境：live MySQL gov_rag + Milvus policy_chunks_v2，BAAI/bge-m3。

## 结果（42 正例，分母=positives）

| 指标 | 基线单路 RRF | Multi-Query | 变化 |
|---|---|---|---|
| hit@1 | 16 | **19** | +3 |
| hit@3 | 26 | **28** | +2 |
| hit@5 | 30 | **32** | +2 |
| hit@10 | 33 | **34** | +1 |
| hit@20 | 35 | 35 | = |
| mrr@10 | 0.5175 | **0.5724** | **+10.6%** |

基线复现正确（与 `full_recall_live.json` 的 rrf 完全一致：16/26/30/33/35, mrr 0.5175）。

## 逐题变化（base→multi）

- **UP（提升）17 题**：Q1 6→5、Q4 2→1、Q5 2→1、Q6 2→1、Q11 5→4、Q21 2→1、Q22 None→26、Q25 4→2、Q26 3→2、Q27 7→3、Q29 15→7、Q30 7→6、Q32 3→2、Q35 None→42、Q38 2→1、Q39 16→13、Q40 4→2。
- **DOWN（下降）5 题**：Q9 1→2、Q16 2→3、Q33 1→3、Q41 4→5、Q42 3→4 —— 全部仍在前 10 内，**无回归到 miss**。
- **持平 16 题**、**gold-not-in-SQL 4 题**（Q2/Q17/Q20/Q23，金标未切成 child，与本题无关）。

## 结论

1. **Multi-Query 在 42 题上全面且稳健地优于单路 RRF**：hit@1 +3、hit@5 +2、mrr@10 +10.6%，**零回归到 miss**。
2. 对比方案 C（纯 BM25 标识符扩展）曾造成 Q4 33→None 稀释回归——Multi-Query 用**完整改写查询走 dense**，不会稀释，故无此副作用。
3. 4 个 gold-not-in-SQL 与 3 个「候选 miss」（Q22 figure、Q35/Q37 code）是**入库侧可检索性**问题（图题注近重复编号、代码块无语义文本），非查询侧可解——需 P1 HyDE/视觉描述治本。

## 落地建议

- P0：把 Multi-Query 扩充 + 加权 RRF 融合接入 `hybrid_retrieve`，**替换澄清门控**（意图识别 + 多轮询问），开关 `retrieval_multi_query_enabled` 默认关闭，改写失败回退原 query。
- P1：HyDE 或视觉描述治代码块/图题注（治 Q22/Q35/Q37 这类候选 miss）。
- P2：cross-encoder reranker 做最终精排。

## 产物

- 评测脚本：`backend/scripts/eval_multi_query.py`（6 题 atom 级）、`backend/scripts/eval_multi_query_full.py`（42 题 needle 级）。
- 结果：`pdf_analysis/acceptance/multi_query_full_live.json`。
