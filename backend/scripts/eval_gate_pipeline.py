"""离线验证「澄清门控」正式实现（query_gate）端到端效果。

对每道金标题：
  1. 混合检索 → 基线直接答 hit@5；
  2. query_gate.evaluate_gate 分层门控（dual_consensus / dispersion 零成本 + minimax LLM 兜底）；
  3. 若判「澄清」→ query_gate.generate_clarifications 生成候选方向 → 逐个重检索算 clarified_hit5；
  4. net_hit = 直接答的题用基线、澄清的题用 clarified。

不碰正式链路、不改索引；只调用 query_gate（真实 LLM：minimax 门控 + V4.1 Flash 澄清）。
"""
import argparse
import json
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import embedding_factory, query_gate
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_ingest import _sha256
from backend.db.session import get_session_factory
from backend.scripts.eval_clarification import retrieve
from backend.scripts.eval_enrichment import QUESTIONS, find_atom, rank_by_atom


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--top-k", type=int, default=5, help="门控看 top-k 子块（模拟 hybrid_retrieve）")
    args = ap.parse_args()

    settings = get_settings()
    document_key = _sha256(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)
    embedder = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k

    rows = []
    with get_session_factory()() as session:
        for item in QUESTIONS:
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**item, "error": "gold atom not found"})
                continue

            fused = retrieve(item["question"], embedder, settings, session, depth)
            rrf_rank, _ = rank_by_atom(fused, atom.atom_id)
            baseline_hit5 = bool(rrf_rank and rrf_rank <= 5)
            sources = fused[:args.top_k]

            decision = query_gate.evaluate_gate(
                sources, query_text=item["question"], settings=settings
            )

            options: list[str] = []
            clarified_hit5 = baseline_hit5
            if decision.action == "clarify":
                options = query_gate.generate_clarifications(
                    item["question"], sources, settings=settings
                )
                clarified_hit5 = False
                for opt in options:
                    of = retrieve(opt, embedder, settings, session, depth)
                    orr, _ = rank_by_atom(of, atom.atom_id)
                    if orr and orr <= 5:
                        clarified_hit5 = True
                        break

            net_hit = baseline_hit5 if decision.action == "answer" else clarified_hit5
            rows.append({
                "question": item["question"],
                "atom_id": atom.atom_id,
                "baseline": {"rrf_rank": rrf_rank, "hit5": baseline_hit5},
                "gate": {
                    "action": decision.action, "source": decision.source,
                    "reason": decision.reason,
                },
                "options": options,
                "clarified_hit5": clarified_hit5,
                "net_hit": net_hit,
            })
            print(
                item["question"][:22],
                f"base={rrf_rank}",
                f"gate={decision.action}({decision.source})",
                f"opts={len(options)}",
                f"clarified={clarified_hit5}",
                f"net_hit={net_hit}",
                flush=True,
            )

    def _gt(r: dict) -> bool:
        return bool(r.get("baseline", {}).get("hit5"))

    summary = {
        "baseline_hit5": sum(_gt(r) for r in rows),
        "net_hit5": sum(bool(r.get("net_hit")) for r in rows),
        "total": len(rows),
        "gate_correct": sum(
            (r.get("gate", {}).get("action") == "answer") == _gt(r) for r in rows if "gate" in r
        ),
        "gate_total": sum(1 for r in rows if "gate" in r),
    }
    report = {
        "collection": settings.milvus_collection,
        "metric": "query_gate 正式实现：基线 hit@5 vs 门控+澄清后 net_hit5；门控准确率 (action==answer)==baseline_hit5",
        "results": rows,
        "summary": summary,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
