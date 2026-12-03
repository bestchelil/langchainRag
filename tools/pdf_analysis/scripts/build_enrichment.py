# -*- coding: utf-8 -*-
"""方案A：为 code/figure 原子生成 AI 语义描述，写入 enrichment.json（只读 bundle/PDF，不写索引）。

后续 ingest 消费 enrichment.json，把描述作为独立的 ai_description 子块入库。
端点/密钥/模型优先取 CLI，其次 ENRICH_* 环境变量，最后回落到 settings 默认值。
可续跑：--out 已存在的原子会被跳过。

关键点：目标模型 deepseek-v4.1-flash 是推理模型，单条「概括这段代码」式的提示会触发
超长推理链（>50s/条，网关 400/超时）。改用「批量 JSON 数组」式提示后，模型直接产出
JSON 数组、零推理开销（~3s/20 条），因此本脚本按 batch 批量生成、请求 JSON 数组。

用法:
  ./.venv/Scripts/python.exe pdf_analysis/scripts/build_enrichment.py \
      --pdf <pdf> --bundle <bundle> --out <enrichment.json> \
      [--base-url URL] [--api-key KEY] [--model M] [--user-agent UA] \
      [--kinds code,figure] [--no-skip-decor] [--limit N] \
      [--batch-size 20] [--max-tokens 800] [--delay 0.2]
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.config import get_settings

_CODE_CAP = 600  # 批量模式下每条代码最多取的字符数（够概括，控制 prompt 体积）
_FIG_CAP = 300

_BATCH_PROMPT = (
    "下面有 {n} 项技术文档内容（代码或插图），每项都附了章节、引导句等上下文。"
    "请分别用一句中文概括每一项的功能或内容：代码不超过 80 字，插图不超过 50 字。"
    "概括代码时务必保留其中出现的核心函数名、宏名、文件名等标识符"
    "（例如 lv_example_canvas、lv_port_disp_template、#if 0 这类字样要原样保留）；"
    "概括插图时保留图号（如 图2.2.1）。"
    "直接输出一个 JSON 字符串数组，恰好 {n} 个元素，按顺序一一对应，"
    "不要输出任何其它文字，不要用 markdown 代码块。\n\n{items}"
)


def sha256_file(path: Path) -> str:
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def context_for(atom, by_id, edges) -> str:
    parts: list[str] = []
    if atom.title_path:
        parts.append("章节: " + " / ".join(atom.title_path))
    for key, label in (
        ("lead_in", "引导句"),
        ("caption", "题注"),
        ("number", "编号"),
        ("figure_text", "图内文字"),
        ("language", "语言"),
    ):
        value = atom.attrs.get(key)
        if value:
            if isinstance(value, (tuple, list)):
                value = " / ".join(str(v) for v in value)
            parts.append(f"{label}: {value}")
    seen: set[str] = set()
    for edge in edges:
        if edge.target_id != atom.atom_id or edge.kind not in {"back_ref_to", "lead_in_of", "number_ref_to"}:
            continue
        src = by_id.get(edge.source_id)
        if src is None or src.kind not in {"prose", "listitem"}:
            continue
        text = src.text.strip()[:160]
        if text and text not in seen:
            seen.add(text)
            parts.append(f"引用/说明: {text}")
    return "\n".join(parts)


def item_block(idx: int, atom, context: str) -> str:
    ctx = context.strip() or "（无上下文）"
    if atom.kind == "code":
        body = atom.text[:_CODE_CAP]
        label = "代码"
    else:
        body = atom.text[:_FIG_CAP]
        label = "题注/图内文字"
    return f"【第{idx}项】{ctx}\n{label}:\n{body}"


def parse_json_array(content: str) -> list[str] | None:
    """从模型输出里稳健地解析出 JSON 字符串数组。失败返回 None。"""
    if not content:
        return None
    content = content.strip()
    if content.startswith("```"):
        parts = content.split("```")
        if len(parts) >= 2:
            content = parts[1]
            if content.startswith("json"):
                content = content[4:]
            content = content.strip()
    start = content.find("[")
    end = content.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        arr = json.loads(content[start : end + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(arr, list):
        return None
    return [str(x) if x is not None else "" for x in arr]


def resolve(kwargs: argparse.Namespace, settings) -> dict:
    """CLI > ENRICH_* env > settings 默认。"""
    env_map = {
        "ENRICH_BASE_URL": "deepseek_base_url",
        "ENRICH_API_KEY": "deepseek_api_key",
        "ENRICH_MODEL": "deepseek_model",
        "ENRICH_USER_AGENT": "deepseek_user_agent",
    }
    cli_map = {
        "base_url": "deepseek_base_url",
        "api_key": "deepseek_api_key",
        "model": "deepseek_model",
        "user_agent": "deepseek_user_agent",
    }
    overrides = {}
    for cli_name, field in cli_map.items():
        value = getattr(kwargs, cli_name, None)
        if value:
            overrides[field] = value
    for env_name, field in env_map.items():
        value = os.environ.get(env_name)
        if value and field not in overrides:
            overrides[field] = value
    return settings.model_copy(update=overrides) if overrides else settings


async def describe_batch(model, atoms, by_id, edges, retries: int, delay: float) -> list[str] | None:
    """对一批 atoms 生成描述，返回与 atoms 等长的列表；失败返回 None。"""
    items = [item_block(i, a, context_for(a, by_id, edges)) for i, a in enumerate(atoms, 1)]
    prompt = _BATCH_PROMPT.format(n=len(atoms), items="\n\n".join(items))
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            text, _usage = await invoke_text(model, prompt)
            arr = parse_json_array(text)
            if arr is not None and len(arr) == len(atoms):
                return arr
            last_error = ValueError(f"解析失败或数量不符: 期望 {len(atoms)}，得到 {0 if arr is None else len(arr)}")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        if attempt < retries:
            await asyncio.sleep(2.0 * attempt)
    if last_error is not None:
        print(f"  batch 失败（{len(atoms)} 项）: {type(last_error).__name__}: {last_error}", flush=True)
    return None


async def describe_atoms(model, atoms, by_id, edges, retries: int, delay: float) -> list[str]:
    """返回与 atoms 等长的描述列表，单条失败置空串；整批失败时二分降级重试。"""
    n = len(atoms)
    summaries = await describe_batch(model, atoms, by_id, edges, retries, delay)
    if summaries is not None:
        return summaries
    if n <= 1:
        return [""]
    mid = n // 2
    left = await describe_atoms(model, atoms[:mid], by_id, edges, retries, delay)
    right = await describe_atoms(model, atoms[mid:], by_id, edges, retries, delay)
    return left + right


async def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base-url")
    ap.add_argument("--api-key")
    ap.add_argument("--model")
    ap.add_argument("--user-agent")
    ap.add_argument("--kinds", default="code,figure")
    ap.add_argument("--no-skip-decor", action="store_true", help="不跳过 caption_missing 的装饰图")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个（调试用）")
    ap.add_argument("--batch-size", type=int, default=10, help="每批请求的原子数")
    ap.add_argument("--max-tokens", type=int, default=0, help="生成 token 上限（0=按 batch-size 自动）")
    ap.add_argument("--delay", type=float, default=0.2, help="每批之间间隔秒数")
    ap.add_argument("--retries", type=int, default=3)
    args = ap.parse_args()

    kinds = {k.strip() for k in args.kinds.split(",") if k.strip()}
    document_key = sha256_file(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)
    by_id = {a.atom_id: a for a in graph.atoms}
    settings = resolve(args, get_settings())
    # 该端点的 DeepSeek V4.1 Flash 是推理模型：先输出 reasoning_content 再输出 content，
    # reasoning 会占用 max_tokens 预算，过小会导致 content 为空（解析失败）。故给足余量。
    max_tokens = args.max_tokens or max(2000, args.batch_size * 250 + 750)
    model = create_model(temperature=0.2, settings=settings, max_tokens=max_tokens)

    atoms = [
        a for a in graph.atoms
        if a.kind in kinds
        and not (a.kind == "figure" and not args.no_skip_decor and "caption_missing" in a.flags)
    ]
    if args.limit:
        atoms = atoms[: args.limit]

    out: dict = {"model": settings.deepseek_model, "document_key": document_key, "descriptions": {}}
    if args.out.exists():
        try:
            existing = json.loads(args.out.read_text(encoding="utf-8"))
            out["descriptions"].update(existing.get("descriptions", {}))
        except (json.JSONDecodeError, OSError):
            pass

    pending = [a for a in atoms if a.atom_id not in out["descriptions"]]
    generated = skipped = len(atoms) - len(pending)
    failed = 0
    batches = [pending[i : i + args.batch_size] for i in range(0, len(pending), args.batch_size)]
    print(f"待生成 {len(pending)} 条（{len(batches)} 批，每批 ≤{args.batch_size}）", flush=True)

    for bi, batch in enumerate(batches, 1):
        summaries = await describe_atoms(model, batch, by_id, graph.edges, args.retries, args.delay)
        for a, summary in zip(batch, summaries):
            if summary.strip():
                out["descriptions"][a.atom_id] = {"text": summary.strip(), "kind": a.kind}
                generated += 1
            else:
                failed += 1
        print(f"  批 {bi}/{len(batches)} 完成（生成 {generated}，失败 {failed}）", flush=True)
        if args.delay:
            await asyncio.sleep(args.delay)

    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(args.out)
    print(
        f"完成: 总 {len(atoms)}，生成 {generated}，跳过(已存在) {skipped}，失败 {failed} → {args.out}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
