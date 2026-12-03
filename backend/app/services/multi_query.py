"""Multi-Query 扩充 + 加权 RRF 融合（docs/25）。

自然语言问题 -> LLM 生成 K 个「检索改写查询」-> 原 query(权重 1.0) + K 改写(权重 w)
每路 dense+sparse -> 加权 RRF 融合。改写只是「检索探针」，不参与答案内容。

设计要点：
- 只在 retrieval_multi_query_enabled 打开时被调用；任何失败都静默回退到原 query 单路，
  绝不阻断检索主链路（扩充是召回增强，不是召回前置条件）。
- 原 query 权重最高，最坏不劣于单路基线（docs/25 实测 42 正例零回归到 miss）。
- 端点复用 query_expansion_*（空值回退 deepseek_*），与问答主模型解耦。
"""
import asyncio
import json
import re

from backend.app.config import Settings
from backend.app.services import model_factory

_MULTI_QUERY_PROMPT = (
    "你是嵌入式技术文档检索专家。下面是用户的一个中文问题。请生成 {k} 个「检索改写查询」："
    "用不同的措辞、角度，或补充关键术语（函数名、宏名、文件名、API 名等）来改写，"
    "帮助向量与关键词检索召回更多相关文档切块。改写必须忠实于原问题意图，不改变问题要问的东西。\n"
    "直接输出一个 JSON 数组：恰好 {k} 个字符串（改写查询），按相关性从高到低排序。"
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}"
)


def _parse_rewrites(content: str, k: int) -> list[str]:
    """从模型输出抠出改写列表，容错 markdown 代码块、前后杂质与「字符串化数组」。

    模型偶发把整个数组转义成一个 JSON 字符串（外层多一层引号），或把数组塞进
    markdown 代码块、前后带说明文字。这里对「整体解析 / 剥一层 / 抠出 [...] 片段」
    三种形态逐一尝试，取第一个能解析成 list 的结果。
    """
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)

    candidates: list[object] = [content]
    try:
        candidates.append(json.loads(content))  # 整体解析：可能是 list，也可能是「字符串化数组」的 str
    except json.JSONDecodeError:
        pass
    start, end = content.find("["), content.rfind("]")
    if start != -1 and end != -1 and end > start:
        candidates.append(content[start:end + 1])  # 抠出 [...] 片段（容错前后杂质）

    for cand in candidates:
        if isinstance(cand, str):
            try:
                cand = json.loads(cand)  # 剥一层：字符串化数组 → 内层 list
            except json.JSONDecodeError:
                continue
        if isinstance(cand, list):
            return [str(x) for x in cand if str(x).strip()][:k]
    return []


def _model_for_rewrites(settings: Settings):
    """改写模型：复用 query_expansion 端点，max_tokens 用 multi_query_max_tokens 放宽。"""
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
        temperature=0.1,
        settings=s,
        user_agent=ua,
        max_tokens=settings.multi_query_max_tokens,
    )


def _run_coro(coro):
    """同步函数里跑协程；若已在事件循环内（异步调用方）则丢到新线程跑，避免嵌套 asyncio.run。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def generate_rewrites(query_text: str, k: int, settings: Settings) -> list[str]:
    """单题生成 K 个改写查询；失败或空结果返回 []（调用方回退原 query 单路）。"""
    try:
        model = _model_for_rewrites(settings)
        prompt = _MULTI_QUERY_PROMPT.format(k=k, question=query_text)
        text, _usage = _run_coro(model_factory.invoke_text(model, prompt))
        rewrites = _parse_rewrites(text, k)
    except Exception:
        return []
    return [r for r in rewrites if r and r.strip() and r.strip() != query_text]


def rrf_fuse_weighted(paths, *, base_k: int = 60) -> list[dict]:
    """加权 RRF：paths = [(dense_hits, sparse_hits, weight), ...]。

    weight 越大越重要（weight=1.0 → k=base_k；weight=0.5 → k=base_k*2）。
    同一 id 在多个 path 命中时 rrf_score 叠加——「多路都说相关」的块天然排前。
    dense/sparse 名次只记第一个 path（原 query）的 rank。
    输出格式与 retrieval_service.rrf_fuse 一致（dense/sparse 分数名次 + rrf_score + rank）。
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
