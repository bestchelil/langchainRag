"""Multi-Query 扩充 + 融合评测（窄化 → 扩充的替代方案）。

对每道金标题：
  1. 基线：原 query 单路 dense + sparse → RRF（hit@5/10）。
  2. LLM 批量生成 K 个「检索改写查询」（JSON 数组的数组，抑制推理模型 reasoning）。
  3. 扩充融合：原 query(权重 1.0) + K 改写(权重 0.5) 每路 dense+sparse → 加权 RRF。
  4. 对比 hit@5/10 + mrr@10，看「多路召回后融合收紧」是否比「单路窄化」更准。

不碰正式链路、不改索引；纯离线评测脚本。
"""
import argparse
import asyncio
import json
import re
from pathlib import Path

from backend.app.config import get_settings
from backend.app.services import embedding_factory, model_factory, retrieval_service as retrieval
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.app.services.vector_store import dense_search, sparse_search
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.structured_ingest import _sha256
from backend.db.session import get_session_factory
from backend.scripts.eval_enrichment import QUESTIONS, find_atom, rank_by_atom

_MULTI_QUERY_PROMPT = """你是嵌入式技术文档检索专家。下面是 {n} 个中文技术问题。
对每个问题，生成 {k} 个「检索改写查询」：用不同的措辞、角度，或补充关键术语（函数名/宏名/文件名/API 名）来改写，帮助向量与关键词检索召回更多相关文档切块。改写必须忠实于原问题意图，不改变问题要问的东西。

直接输出一个 JSON 数组的数组（array of arrays）：外层数组恰好 {n} 个元素，每个元素是恰好 {k} 个字符串的数组（例如 [["改写1","改写2"],["改写3","改写4"]]），按顺序一一对应上面每个问题。不要输出任何其它内容，不要用 markdown 代码块。

问题列表：
{questions}"""


def _parse_nested(content: str) -> list[list[str]]:
    """从模型输出抠出「数组的数组」，容错 markdown 代码块与前后杂质。"""
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("["), content.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        parsed = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    out = []
    for row in parsed:
        if isinstance(row, list):
            out.append([str(x) for x in row if str(x).strip()])
        elif isinstance(row, str):
            # 模型偶发把内层数组转义成字符串（外层每个元素是 "[...]" 的 JSON 字符串），
            # 剥一层再解析，兼容「字符串化数组」的不稳定输出。
            try:
                inner = json.loads(row)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(inner, list):
                out.append([str(x) for x in inner if str(x).strip()])
    return out


def _multi_model(settings):
    """改写模型：复用 query_expansion 端点，但 max_tokens 放宽以容纳完整改写查询。"""
    base_url = settings.query_expansion_base_url or settings.deepseek_base_url
    api_key = settings.query_expansion_api_key or settings.deepseek_api_key
    model_name = settings.query_expansion_model or settings.deepseek_model
    ua = settings.query_expansion_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(update={
        "deepseek_base_url": base_url,
        "deepseek_api_key": api_key,
        "deepseek_model": model_name,
        "deepseek_user_agent": ua,
    })
    return model_factory.create_model(
        temperature=0.1, settings=s, user_agent=ua, max_tokens=16000,
    )


def _expand_batch(batch: list[str], k: int, settings) -> list[list[str]]:
    """单批生成 K 个改写查询（JSON 数组的数组，抑制 reasoning）。"""
    model = _multi_model(settings)
    numbered = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(batch))
    prompt = _MULTI_QUERY_PROMPT.format(n=len(batch), k=k, questions=numbered)
    text, _usage = _run_coro(model_factory.invoke_text(model, prompt))
    parsed = _parse_nested(text)
    print(
        f"[expand] {len(batch)}题 raw={len(text or '')}ch parsed={len(parsed)}",
        flush=True,
    )
    if len(parsed) < len(batch):
        print(f"[expand] 解析条数不足，raw 前 300 字符: {(text or '')[:300]!r}", flush=True)
    while len(parsed) < len(batch):
        parsed.append([])
    return [parsed[i][:k] for i in range(len(batch))]


def expand_multi(questions: list[str], k: int, settings, batch_size: int = 3) -> list[list[str]]:
    """分批批量生成改写查询——推理模型在批量任务变大时 reasoning 爆炸会吞掉
    max_tokens 导致空 content，所以按小批（默认 3 题/批）切分，每批一次 LLM 调用。"""
    all_expansions: list[list[str]] = []
    for start in range(0, len(questions), batch_size):
        batch = questions[start:start + batch_size]
        all_expansions.extend(_expand_batch(batch, k, settings))
    return all_expansions


def _run_coro(coro):
    """同步脚本入口无嵌套 loop，直接 asyncio.run 即可；保留 query_gate 同款容错。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def rrf_fuse_weighted(paths, *, base_k: int = 60) -> list[dict]:
    """加权 RRF：paths = [(dense_hits, sparse_hits, weight), ...]。

    weight 越大越重要（weight=1.0 → k=base_k；weight=0.5 → k=base_k*2）。
    同一 id 在多个 path 命中时 rrf_score 叠加——「多路都说相关」的块天然排前。
    dense/sparse 名次只记第一个 path（原 query）的 rank。
    """
    by_id: dict[str, dict] = {}

    def _absorb(hits, path, k):
        for rank0, hit in enumerate(hits):
            row = by_id.setdefault(
                hit["id"],
                {
                    **hit,
                    "dense_score": None, "dense_rank": None,
                    "sparse_score": None, "sparse_rank": None,
                    "rrf_score": 0.0,
                },
            )
            if row[f"{path}_rank"] is None:
                row[f"{path}_score"] = hit["score"]
                row[f"{path}_rank"] = rank0 + 1
            row["rrf_score"] += 1.0 / (k + rank0 + 1)

    for dense, sparse, weight in paths:
        k = base_k / weight if weight else base_k
        _absorb(dense, "dense", k)
        _absorb(sparse, "sparse", k)

    fused = sorted(by_id.values(), key=lambda r: -r["rrf_score"])
    for rank, row in enumerate(fused):
        row["rank"] = rank + 1
    return fused


def retrieve_one(question, embedder, settings, session, depth):
    """基线：原 query 单路 dense+sparse → rrf。"""
    vec = embedder.embed_query(question)
    dense = dense_search(vec, depth, settings=settings)
    sparse = sparse_search(tokenize_zh(question), depth, settings=settings)
    fused = retrieval.rrf_fuse(dense, sparse, k=settings.retrieval_rrf_k)
    retrieval._backfill_child_source(session, fused)
    return fused


def retrieve_multi(queries, embedder, settings, session, depth, *, weight=0.5):
    """扩充融合：原 query(weight 1.0) + K 改写(weight) 每路 dense+sparse → 加权 rrf。"""
    paths = []
    for i, q in enumerate(queries):
        w = 1.0 if i == 0 else weight
        vec = embedder.embed_query(q)
        dense = dense_search(vec, depth, settings=settings)
        sparse = sparse_search(tokenize_zh(q), depth, settings=settings)
        paths.append((dense, sparse, w))
    fused = rrf_fuse_weighted(paths, base_k=settings.retrieval_rrf_k)
    retrieval._backfill_child_source(session, fused)
    return fused


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--k", type=int, default=3, help="每题的改写查询数")
    ap.add_argument("--weight", type=float, default=0.5, help="改写查询的融合权重")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部，smoke 用）")
    args = ap.parse_args()

    settings = get_settings()
    document_key = _sha256(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)
    embedder = embedding_factory.create_embedding(settings)
    depth = settings.retrieval_recall_k

    items = QUESTIONS[:args.limit] if args.limit else QUESTIONS

    # ① 批量生成改写查询（一次 LLM 调用）。
    questions = [it["question"] for it in items]
    expansions = expand_multi(questions, args.k, settings)
    for it, ex in zip(items, expansions):
        print(f"改写 {len(ex)}: {it['question'][:20]}", flush=True)
        for e in ex:
            print("   -", e, flush=True)

    rows = []
    with get_session_factory()() as session:
        for item, ex in zip(items, expansions):
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**item, "error": "gold atom not found"})
                continue

            base_fused = retrieve_one(item["question"], embedder, settings, session, depth)
            base_rank, _ = rank_by_atom(base_fused, atom.atom_id)

            multi_fused = retrieve_multi(
                [item["question"]] + ex, embedder, settings, session, depth, weight=args.weight
            )
            multi_rank, _ = rank_by_atom(multi_fused, atom.atom_id)

            rows.append({
                **{kk: item[kk] for kk in ("question", "kind", "title_contains", "text_contains")},
                "atom_id": atom.atom_id,
                "rewrites": ex,
                "baseline_rank": base_rank,
                "multi_rank": multi_rank,
            })
            print(
                item["question"][:22],
                f"base={base_rank}",
                f"multi={multi_rank}",
                f"(k={len(ex)}, w={args.weight})",
                flush=True,
            )

    def _mrr(rows, key):
        n = len(rows)
        if not n:
            return 0.0
        return round(sum(1 / r[key] for r in rows if r.get(key) and r[key] <= 10) / n, 4)

    summary = {
        "total": len(rows),
        "k": args.k,
        "weight": args.weight,
        "baseline_hit5": sum(bool(r.get("baseline_rank") and r["baseline_rank"] <= 5) for r in rows),
        "baseline_hit10": sum(bool(r.get("baseline_rank") and r["baseline_rank"] <= 10) for r in rows),
        "multi_hit5": sum(bool(r.get("multi_rank") and r["multi_rank"] <= 5) for r in rows),
        "multi_hit10": sum(bool(r.get("multi_rank") and r["multi_rank"] <= 10) for r in rows),
        "baseline_mrr10": _mrr(rows, "baseline_rank"),
        "multi_mrr10": _mrr(rows, "multi_rank"),
    }
    report = {
        "collection": settings.milvus_collection,
        "database_url": settings.database_url,
        "metric": "基线单路 RRF hit@5/10 vs Multi-Query 扩充融合（原 query 权重1.0 + K改写权重w）hit@5/10",
        "results": rows,
        "summary": summary,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
