"""离线验证「检索后澄清 + 置信度门控」方案（用户 m02500 方案）的可行性。

对每道金标题，做四件事：
  1. 现有混合检索 fused top-K → 得到「直接答」基线命中（hit@5）；
  2. 打两种门控信号（对比）：
       - 无模型启发式：rrf_margin（top1-top2 rrf 分差）+ 文档聚集度（top-K 最频繁文档占比）；
       - LLM 判断：看问题 + 检索切块，输出 confident 布尔；
  3. 生成候选意图方向（LLM，grounded 在检索切块上，2~4 个）；
  4. option recall：逐个方向重检索，看金标块是否 hit@5（模拟用户点选正确方向）。

不碰正式链路、不改索引、不改检索实现；纯离线评测脚本。
"""
import argparse
import asyncio
import json
import re
from collections import Counter
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import embedding_factory, model_factory, retrieval_service as retrieval
from backend.app.services.query_expansion import _model_for_expansion
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_ingest import _sha256
from backend.db.session import get_session_factory
from backend.scripts.eval_enrichment import QUESTIONS, find_atom, rank_by_atom

_CLARIFY_PROMPT = """你是嵌入式技术文档检索助手。下面是用户的一个中文问题，以及检索系统返回的若干文档切块（按相关度排序，每条是「[类型] 标题 :: 内容」）。

请完成两件事：
1. 判断：仅凭这些切块，能否**确信**地回答用户问题（即切块里已包含明确、唯一、直接的答案线索）？
2. 无论是否确信，都基于这些切块，推断用户可能真正想找的 2~4 个具体「意图方向/子问题」（用于让用户点选消歧）。

直接输出一个 JSON 对象，不要用 markdown 代码块，不要输出任何其它内容：
{{"confident": true或false, "reason": "一句话理由", "options": ["方向1", "方向2", "..."]}}

约束：
- options 每个方向都必须能对应到上面至少一个切块的内容，禁止编造切块里没有的方向。
- 方向用中文短句写，尽量带上关键英文标识符（函数名/宏名/文件名）。
- 如果切块分散、相互矛盾或没直接命中问题，confident 应为 false。

问题：{question}

检索切块：
{chunks}"""


def _parse_clarify(content):
    """从模型输出抠出 JSON 对象 {confident, reason, options}，容错 markdown 与杂质。"""
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    options = [str(x) for x in (obj.get("options") or []) if str(x).strip()]
    return {
        "confident": bool(obj.get("confident")),
        "reason": str(obj.get("reason", "")),
        "options": options[:4],
    }


def _chunk_view(row):
    meta = row.get("source_metadata") or {}
    title = " / ".join(meta.get("title_path") or [])
    content = (row.get("content") or "").strip().replace("\n", " ")[:160]
    kind = row.get("block_type") or meta.get("strategy") or "?"
    return f"[{kind}] {title} :: {content}"


def retrieve(question, embedder, settings, session, depth):
    """混合检索一次，返回 backfill 后的 fused（含 source_metadata）。"""
    vec = embedder.embed_query(question)
    dense = dense_search(vec, depth, settings=settings)
    sparse = sparse_search(tokenize_zh(question), depth, settings=settings)
    fused = retrieval.rrf_fuse(dense, sparse, k=settings.retrieval_rrf_k)
    retrieval._backfill_child_source(session, fused)
    return fused


def heuristic_signals(fused, k=10):
    """无模型确信度信号：rrf 分差 + 文档聚集度 + 双路强一致。

    dual_consensus = top1 块在 dense 与 sparse 两路都 rank1：语义与字面同时
    把同一个块推到第一，是最强的「直接答」信号——专门治 LLM 对 figure 类
    （只有 caption、信息不足）的误判。
    """
    head = fused[:k]
    dual = bool(head and head[0].get("dense_rank") == 1 and head[0].get("sparse_rank") == 1)
    if len(head) < 2:
        return {
            "rrf_margin": None, "doc_unique": len(head),
            "doc_concentration": 1.0, "dual_consensus": dual,
        }
    margin = head[0]["rrf_score"] - head[1]["rrf_score"]
    docs = [r.get("document_id") for r in head if r.get("document_id")]
    if not docs:
        return {
            "rrf_margin": margin, "doc_unique": 0,
            "doc_concentration": 0.0, "dual_consensus": dual,
        }
    cnt = Counter(docs)
    top_n = cnt.most_common(1)[0][1]
    return {
        "rrf_margin": margin,
        "doc_unique": len(cnt),
        "doc_concentration": top_n / len(docs),
        "dual_consensus": dual,
    }


def clarify(question, fused, settings):
    """一次 LLM 调用：输出 {confident, reason, options}（grounded）。"""
    model = _model_for_expansion(settings)
    chunks = "\n".join(_chunk_view(r) for r in fused[:8])
    prompt = _CLARIFY_PROMPT.format(question=question, chunks=chunks)
    text, _usage = asyncio.run(model_factory.invoke_text(model, prompt))
    return _parse_clarify(text), text


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--top-k", type=int, default=8, help="喂给 LLM 的检索切块数")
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

            rec = {k: item[k] for k in ("question", "kind", "title_contains", "text_contains")}
            rec["atom_id"] = atom.atom_id
            rec["baseline"] = {"rrf_rank": rrf_rank, "hit5": bool(rrf_rank and rrf_rank <= 5)}
            rec["heuristic"] = heuristic_signals(fused, k=10)

            parsed, raw = clarify(item["question"], fused, settings)
            rec["llm_raw"] = raw[:200]
            if parsed is None:
                rec["llm"] = {"error": "parse failed", "confident": None, "options": []}
                rec["option_recall"] = []
                rec["clarified_hit5"] = False
                rec["final_confident"] = rec["heuristic"]["dual_consensus"]
                rec["net_hit"] = rec["baseline"]["hit5"] if rec["final_confident"] else False
                rows.append(rec)
                print(item["question"][:24], "base", rrf_rank, "LLM parse FAIL", flush=True)
                continue

            rec["llm"] = parsed
            recall = []
            for opt in parsed["options"]:
                opt_fused = retrieve(opt, embedder, settings, session, depth)
                opt_rank, _ = rank_by_atom(opt_fused, atom.atom_id)
                recall.append({"option": opt, "rrf_rank": opt_rank, "hit5": bool(opt_rank and opt_rank <= 5)})
            rec["option_recall"] = recall
            rec["clarified_hit5"] = any(r["hit5"] for r in recall)
            # 混合门控：LLM 判断 OR 无模型「双路强一致」硬规则（治 figure 类误判）。
            rec["final_confident"] = bool(parsed["confident"]) or rec["heuristic"]["dual_consensus"]
            rec["net_hit"] = rec["baseline"]["hit5"] if rec["final_confident"] else rec["clarified_hit5"]

            rows.append(rec)
            print(
                item["question"][:22],
                f"base={rrf_rank}",
                f"heu(margin={rec['heuristic']['rrf_margin']},conc={rec['heuristic']['doc_concentration']},dual={rec['heuristic']['dual_consensus']})",
                f"llm_confident={parsed['confident']}",
                f"final_confident={rec['final_confident']}",
                f"clarified_hit5={rec['clarified_hit5']}",
                f"net_hit={rec['net_hit']}",
                flush=True,
            )

    # 门控 ground truth：基线 hit@5 的题应「直接答」，miss 的题应「澄清」。
    def _gt(r):
        return bool(r.get("baseline", {}).get("hit5"))

    summary = {
        "baseline_hit5": sum(_gt(r) for r in rows if "baseline" in r),
        "clarified_hit5": sum(bool(r.get("clarified_hit5")) for r in rows if "clarified_hit5" in r),
        "net_hit5": sum(bool(r.get("net_hit")) for r in rows if "net_hit" in r),
        "total": sum(1 for r in rows if "baseline" in r),
        "gate": {
            "llm_correct": sum(
                r.get("llm", {}).get("confident") == _gt(r)
                for r in rows if "baseline" in r and r.get("llm", {}).get("confident") is not None
            ),
            "llm_total": sum(
                1 for r in rows if "baseline" in r and r.get("llm", {}).get("confident") is not None
            ),
            "final_correct": sum(
                bool(r.get("final_confident")) == _gt(r)
                for r in rows if "baseline" in r and "final_confident" in r
            ),
            "final_total": sum(
                1 for r in rows if "baseline" in r and "final_confident" in r
            ),
        },
    }
    report = {
        "collection": settings.milvus_collection,
        "database_url": settings.database_url,
        "metric": "基线直接答 hit@5 vs 澄清后（点选正确方向重检索）hit@5；门控信号对比（无模型 vs LLM）",
        "results": rows,
        "summary": summary,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
