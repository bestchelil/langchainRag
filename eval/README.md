# RAG 检索质量评测（`eval/`）

本目录提供一套可复现的检索评测脚本与黄金样例集，统一输出 **HitRate@K、Recall@K、MRR、NDCG@K** 四项指标。

## 1. 离线回归评测（默认，无需数据库与 API Key）

离线模式用概念集合余弦相似度模拟语义召回，并直接复用项目生产代码中的 `tokenize_zh()`、`rrf_merge_with_details()` 和 `mmr_rerank()`，用于验证多路融合与精排编排逻辑（**不代表真实线上 Embedding 模型得分**）：

```powershell
uv run python -m eval.run_eval --top-k 3
```

## 2. 线上真实知识库评测

准备好 20～50 条绑定真实 `chunk_id` 的标注问题集（结构同 `sample_dataset.json`，仅需 `queries` 字段），在配置好 `backend/.env` 后执行：

```powershell
uv run python -m eval.run_eval --live --kb-id <你的知识库ID> --dataset eval/my_golden.json --top-k 5 --output eval/report.json
```

> 建议在简历或汇报中明确标注评测数据来源（离线合成回归 vs 线上真实标注集）。
