"""Semantic recall benchmark for 方案A enrichment (code/figure AI descriptions).

For each natural-language question, identify its gold atom by (kind, title substring,
text substring) from the bundle graph, then measure whether hybrid RRF recall surfaces
that atom (canonical child OR its ai_description child) within top-k.

Run it twice — once against the live index (before) and once against an isolated
enrichment index (after) via DATABASE_URL / MILVUS_COLLECTION env overrides.
"""
import argparse
import json
import time
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import embedding_factory, retrieval_service as retrieval
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_ingest import _sha256
from backend.db.session import get_session_factory


QUESTIONS = [
    {
        "question": "LVGL 无操作系统移植时，在定时器的周期回调函数里如何驱动 LVGL 的心跳节拍？",
        "kind": "code", "title_contains": "修改工程文件", "text_contains": "HAL_TIM_PeriodElapsedCallback",
    },
    {
        "question": "如何启用 LVGL 官方提供的显示驱动和输入驱动模板文件？",
        "kind": "code", "title_contains": "修改工程文件", "text_contains": "lv_port_disp_template",
    },
    {
        "question": "LVGL 如何给一个对象设置线条的颜色样式？",
        "kind": "code", "title_contains": "线条属性", "text_contains": "lv_obj_set_style_line_color",
    },
    {
        "question": "LVGL 画布控件示例里如何创建用于自定义绘制的画布对象？",
        "kind": "code", "title_contains": "画布", "text_contains": "lv_example_canvas",
    },
    {
        "question": "LVGL 仪表盘控件示例程序的入口函数是什么？",
        "kind": "code", "title_contains": "lv_meter", "text_contains": "lv_example_meter_1",
    },
    {
        "question": "LVGL 无操作系统移植时，Middlewares 目录下各分组的文件夹结构是怎样的？",
        "kind": "figure", "title_contains": "向工程添加文件", "text_contains": "图2.2.1",
    },
]


def find_atom(graph, kind, title_substr, text_substr):
    for atom in graph.atoms:
        if atom.kind != kind:
            continue
        title = " / ".join(atom.title_path)
        if title_substr in title and text_substr in atom.text:
            return atom
    return None


def rank_by_atom(rows, atom_id):
    for i, row in enumerate(rows, 1):
        meta = row.get("source_metadata") or {}
        if meta.get("atom_id") == atom_id:
            strategy = meta.get("strategy")
            return i, strategy == "ai_description"
    return None, False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--pdf', type=Path, required=True)
    ap.add_argument('--bundle', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()

    settings = get_settings()
    document_key = _sha256(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)

    model = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k
    rows = []
    with get_session_factory()() as session:
        for item in QUESTIONS:
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**item, "error": "gold atom not found", "rank": None})
                continue
            vector = model.embed_query(item["question"])
            tokens = tokenize_zh(item["question"])
            dense = dense_search(vector, depth, settings=settings)
            bm25 = sparse_search(tokens, depth, settings=settings)
            fused = retrieval.rrf_fuse(dense, bm25, k=settings.retrieval_rrf_k)
            for hits in (dense, bm25, fused):
                retrieval._backfill_child_source(session, hits)
            rrf_rank, is_description = rank_by_atom(fused, atom.atom_id)
            dense_rank, _ = rank_by_atom(dense, atom.atom_id)
            rows.append({
                **{k: item[k] for k in ("question", "kind", "title_contains", "text_contains")},
                "atom_id": atom.atom_id, "rrf_rank": rrf_rank, "dense_rank": dense_rank,
                "hit_is_description": is_description,
            })
            print(rows[-1]["question"][:30], "rrf", rrf_rank, "dense", dense_rank,
                  "desc" if is_description else "canon", flush=True)
    report = {
        "collection": settings.milvus_collection,
        "database_url": settings.database_url,
        "metric": "first RRF/dense rank of the gold atom's child (canonical or ai_description)",
        "results": rows,
        "summary": {
            "total": len(rows),
            "rrf_hit5": sum(bool(r.get("rrf_rank") and r["rrf_rank"] <= 5) for r in rows),
            "rrf_hit10": sum(bool(r.get("rrf_rank") and r["rrf_rank"] <= 10) for r in rows),
            "hit_via_description": sum(bool(r.get("hit_is_description")) for r in rows),
        },
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
