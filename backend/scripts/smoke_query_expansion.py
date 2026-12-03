"""查询侧标识符扩展（方案C）接入后的冒烟测试：对 6 题金集调用真实 hybrid_retrieve。

开启 retrieval_query_expansion_enabled 后，验证金原子是否进入 top-5 sources
（对照 baseline 关闭时的 3/6）。用真实 CPA 网关 + 真实索引（policy_chunks_v2）。
"""
import argparse
import json
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import retrieval_service as retrieval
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

    base = get_settings()
    # 冒烟：开启扩展，端点/模型走 .env 的 query_expansion_* 配置。
    settings = base.model_copy(update={"retrieval_query_expansion_enabled": True})

    document_key = _sha256(args.pdf)
    graph = build_document_graph(
        load_structured_bundle(args.bundle, preserve_captions=True), document_key=document_key
    )

    rows = []
    with get_session_factory()() as session:
        for item in QUESTIONS:
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**{k: item[k] for k in ("question", "kind")}, "error": "gold not found"})
                continue
            result = retrieval.hybrid_retrieve(session, item["question"], top_k=5, settings=settings)
            rank, is_desc = rank_by_atom(result.sources, atom.atom_id)
            rows.append({
                "question": item["question"], "atom_id": atom.atom_id,
                "rank": rank, "hit_is_description": is_desc,
                "sources_top": [s.get("id") for s in result.sources[:3]],
            })
            print(item["question"][:26], "=>", "rank", rank, flush=True)

    summary = {
        "expansion_enabled": True,
        "rrf_hit5": sum(bool(r.get("rank") and r["rank"] <= 5) for r in rows),
        "total": len(rows),
    }
    report = {"settings_collection": settings.milvus_collection, "results": rows, "summary": summary}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
