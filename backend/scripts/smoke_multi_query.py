"""冒烟验证 Multi-Query 接入 hybrid_retrieve（真实 LLM + 真实 Milvus/MySQL）。

对 6 个 LVGL 金标问题，逐题：
  1. 调 multi_query.generate_rewrites 打印改写（真实推理模型调用）；
  2. 调 retrieval_service.hybrid_retrieve（multi_query_enabled=True）拿 top5；
  3. rank_by_atom 对比金标 atom 在 top5 里的名次。

不改任何库，只读。验证「多路融合返回正常 + 改写失败可回退原 query」。
"""
import argparse
import json
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import multi_query, retrieval_service as retrieval
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_ingest import _sha256
from backend.db.session import get_session_factory
from backend.scripts.eval_enrichment import QUESTIONS, find_atom, rank_by_atom


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--pdf', type=Path, required=True)
    ap.add_argument('--bundle', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()

    settings = get_settings().model_copy(update={
        "retrieval_multi_query_enabled": True,
        "retrieval_gate_enabled": False,
        "retrieval_query_expansion_enabled": False,
    })
    document_key = _sha256(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)

    rows = []
    with get_session_factory()() as session:
        for item in QUESTIONS:
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**item, "error": "gold atom not found", "rank": None})
                print(item["question"][:24], "gold-not-found", flush=True)
                continue
            rewrites = multi_query.generate_rewrites(
                item["question"], settings.multi_query_k, settings
            )
            result = retrieval.hybrid_retrieve(
                session, item["question"], top_k=5, settings=settings
            )
            rank, is_desc = rank_by_atom(result.sources, atom.atom_id)
            rows.append({
                "question": item["question"], "kind": item["kind"],
                "atom_id": atom.atom_id, "rank": rank,
                "hit_is_description": is_desc, "rewrites": rewrites,
                "num_sources": len(result.sources),
            })
            print(f"[{item['kind']}] {item['question'][:26]}...", flush=True)
            print("  rewrites:", json.dumps(rewrites, ensure_ascii=False), flush=True)
            print("  gold rank:", rank, "desc" if is_desc else "canon",
                  f"| sources={len(result.sources)}", flush=True)

    summary = {
        "total": len(rows),
        "hit5": sum(bool(r.get("rank") and r["rank"] <= 5) for r in rows),
        "hit10": sum(bool(r.get("rank") and r["rank"] <= 10) for r in rows),
        "avg_rewrites": round(sum(len(r.get("rewrites") or []) for r in rows) / max(len(rows), 1), 2),
    }
    args.output.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
