"""查询侧扩展（方案C）效果评测：自然语言问题 -> LLM 扩出候选标识符 -> 检索。

对比三种检索式在同一 6 题金集上的 rrf/dense/sparse 命中：
  - baseline        : 原问题
  - sparse-expanded : dense 用原问题，sparse(BM25) 用「原问题 + 标识符」
  - full-expanded   : dense 与 sparse 都用「原问题 + 标识符」

在现有索引上直接跑（不重建、不稀释），gold 原子定位复用 eval_enrichment 的
find_atom / rank_by_atom。LLM 端点走 ENRICH_* 环境变量（默认 CPA 网关）。
"""
import argparse
import asyncio
import json
import os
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

_EXPAND_PROMPT = """你是嵌入式技术文档检索助手。下面给出一组用户的中文问题。对每个问题，请推断该问题答案的代码或文档中最可能出现的英文标识符（函数名、宏名、文件名、API 名、结构体名、寄存器名等），用于辅助关键词检索。

要求：
1. 直接输出一个 JSON 数组的数组：外层数组每个元素对应一个输入问题，内层数组是该问题的候选标识符列表（字符串）。
2. 每个标识符要原样精确（例如 lv_example_canvas、lv_port_disp_template、HAL_TIM_PeriodElapsedCallback），不要加 .c/.h 后缀或括号，不要编造不存在的符号。
3. 某个问题推断不出标识符时输出空数组 []。
4. 不要输出任何其它内容，不要用 markdown 代码块。

问题列表：
{numbered}"""


def parse_json(content: str):
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("["), content.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return None


def expand_queries(questions, settings):
    """返回与 questions 等长的标识符列表（每个元素是 list[str]）。"""
    base_url = os.environ.get("ENRICH_BASE_URL") or settings.deepseek_base_url
    api_key = os.environ.get("ENRICH_API_KEY") or settings.deepseek_api_key
    model_name = os.environ.get("ENRICH_MODEL") or settings.deepseek_model
    ua = os.environ.get("ENRICH_USER_AGENT") or settings.deepseek_user_agent
    s = settings.model_copy(update={
        "deepseek_base_url": base_url,
        "deepseek_api_key": api_key,
        "deepseek_model": model_name,
        "deepseek_user_agent": ua,
    })
    model = model_factory.create_model(temperature=0.1, settings=s, user_agent=ua, max_tokens=8000)
    numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    text, _usage = asyncio.run(model_factory.invoke_text(model, _EXPAND_PROMPT.format(numbered=numbered)))
    print("RAW_EXPANSION", repr(text), flush=True)
    parsed = parse_json(text)
    if not isinstance(parsed, list) or len(parsed) != len(questions):
        raise RuntimeError(f"扩展输出解析失败：期望 {len(questions)} 组，得到 {parsed!r}")
    result = []
    for item in parsed:
        if not isinstance(item, list):
            item = [item]
        result.append([str(x) for x in item if str(x).strip()])
    return result


def run_retrieval(question, ids, settings, embedder):
    """按三种检索式各召回一次，返回 (dense_rank, sparse_rank, rrf_rank, is_desc)。"""
    out = {}
    orig = question
    ids_str = " ".join(ids)
    joined = (orig + " " + ids_str).strip() if ids_str else orig

    def _measure(dense_q, sparse_q):
        vec = embedder.embed_query(dense_q)
        dense = dense_search(vec, settings.retrieval_recall_k, settings=settings)
        sp = sparse_search(tokenize_zh(sparse_q), settings.retrieval_recall_k, settings=settings)
        fused = retrieval.rrf_fuse(dense, sp, k=settings.retrieval_rrf_k)
        return dense, sp, fused

    for variant, (dq, sq) in {
        "baseline": (orig, orig),
        "sparse_expanded": (orig, joined),
        "full_expanded": (joined, joined),
    }.items():
        dense, sp, fused = _measure(dq, sq)
        out[variant] = {
            "dense_hits": dense, "sparse_hits": sp, "fused": fused,
        }
    return out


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
    embedder = embedding_factory.create_embedding(settings)

    questions = [q["question"] for q in QUESTIONS]
    identifiers = expand_queries(questions, settings)
    for q, ids in zip(questions, identifiers):
        print("EXPAND", q[:26], "=>", ids, flush=True)

    rows = []
    with get_session_factory()() as session:
        for item, ids in zip(QUESTIONS, identifiers):
            atom = find_atom(graph, item["kind"], item["title_contains"], item["text_contains"])
            if atom is None:
                rows.append({**item, "error": "gold atom not found"})
                continue
            variants = run_retrieval(item["question"], ids, settings, embedder)
            rec = {k: item[k] for k in ("question", "kind", "title_contains", "text_contains")}
            rec["atom_id"] = atom.atom_id
            rec["identifiers"] = ids
            rec["variants"] = {}
            for vname, v in variants.items():
                for hits in (v["dense_hits"], v["sparse_hits"], v["fused"]):
                    retrieval._backfill_child_source(session, hits)
                rrf_rank, is_desc = rank_by_atom(v["fused"], atom.atom_id)
                dense_rank, _ = rank_by_atom(v["dense_hits"], atom.atom_id)
                sparse_rank, _ = rank_by_atom(v["sparse_hits"], atom.atom_id)
                rec["variants"][vname] = {
                    "rrf_rank": rrf_rank, "dense_rank": dense_rank,
                    "sparse_rank": sparse_rank, "hit_is_description": is_desc,
                }
            rows.append(rec)
            print(rec["question"][:24],
                  " | ".join(f"{k}:rrf{rec['variants'][k]['rrf_rank']}/d{rec['variants'][k]['dense_rank']}/s{rec['variants'][k]['sparse_rank']}"
                             for k in ("baseline", "sparse_expanded", "full_expanded")),
                  flush=True)

    summary = {}
    for vname in ("baseline", "sparse_expanded", "full_expanded"):
        r5 = sum(bool(r["variants"].get(vname, {}).get("rrf_rank") and
                      r["variants"][vname]["rrf_rank"] <= 5) for r in rows if "variants" in r)
        r10 = sum(bool(r["variants"].get(vname, {}).get("rrf_rank") and
                       r["variants"][vname]["rrf_rank"] <= 10) for r in rows if "variants" in r)
        summary[vname] = {"rrf_hit5": r5, "rrf_hit10": r10}
    report = {
        "collection": settings.milvus_collection,
        "database_url": settings.database_url,
        "metric": "gold atom 首次出现名次（rrf/dense/sparse 三路，canonical 或 ai_description 皆算命中）",
        "results": rows,
        "summary": summary,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
