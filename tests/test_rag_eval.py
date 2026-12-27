"""RAG 检索评测脚本（eval.run_eval）单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from eval.run_eval import compute_metrics, format_markdown_table, run_offline_eval


def test_compute_metrics_exact_values() -> None:
    m = compute_metrics(["a", "b", "c"], ["b", "d"], top_k=3)
    assert m["hit_rate"] == 1.0
    assert m["recall"] == 0.5
    assert m["mrr"] == 0.5
    assert 0.35 < m["ndcg"] < 0.45

    empty = compute_metrics(["x", "y"], ["z"], top_k=2)
    assert empty == {"hit_rate": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0}


def test_offline_eval_runs_on_sample_dataset() -> None:
    dataset = json.loads(Path("eval/sample_dataset.json").read_text(encoding="utf-8"))
    results = run_offline_eval(dataset, top_k=3)
    assert set(results.keys()) == {"dense_only", "sparse_only", "hybrid_rrf", "hybrid_rrf_mmr"}
    assert results["hybrid_rrf"]["hit_rate"] >= results["sparse_only"]["hit_rate"]
    table = format_markdown_table(results, top_k=3)
    assert "HitRate@3" in table
    assert "hybrid_rrf_mmr" in table
