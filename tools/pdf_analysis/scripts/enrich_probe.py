# -*- coding: utf-8 -*-
"""可行性探针：验证现有 DeepSeek LLM 能否为 code/figure 原子生成语义描述（只读，不写任何索引）。

用法: ./.venv/Scripts/python.exe pdf_analysis/scripts/enrich_probe.py <bundle_dir> [--limit N]
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph
from backend.app.services.model_factory import create_model, invoke_text
from backend.app.config import get_settings

_CODE_PROMPT = (
    "下面是一段技术文档中的代码，以及它的上下文（章节、引导句、图注/编号）。"
    "请用一句中文概括：这段代码的功能、用到的关键 API/函数/符号，以及它在文档中的作用。"
    "不要复述代码本身，控制在 60 字以内，直接给结论。\n\n"
    "上下文：{context}\n\n代码：\n{code}"
)

_FIG_PROMPT = (
    "下面是一张技术文档插图，只给了题注和上下文（章节、引导句、回指句、图内文字）。"
    "请用一句中文概括：这张图展示的内容和用途。控制在 40 字以内，直接给结论。\n\n"
    "上下文：{context}\n\n题注：{caption}"
)


def context_for(atom, by_id, edges):
    parts = []
    if atom.title_path:
        parts.append("章节：" + " / ".join(atom.title_path))
    for name in ("lead_in", "caption", "figure_text", "number", "language"):
        value = atom.attrs.get(name)
        if value:
            parts.append(f"{name}: {value}")
    # 一跳回指/引用：source -> this atom 的 prose 原文
    for edge in edges:
        if edge.target_id != atom.atom_id or edge.kind not in {"back_ref_to", "lead_in_of", "number_ref_to"}:
            continue
        src = by_id.get(edge.source_id)
        if src is not None and src.kind in {"prose", "listitem"}:
            parts.append(f"{edge.kind}: {src.text.strip()[:120]}")
    return "\n".join(parts)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--limit", type=int, default=3)
    args = ap.parse_args()

    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key="probe")
    by_id = {a.atom_id: a for a in graph.atoms}

    overrides = {}
    env_map = {
        "ENRICH_BASE_URL": "deepseek_base_url",
        "ENRICH_API_KEY": "deepseek_api_key",
        "ENRICH_MODEL": "deepseek_model",
        "ENRICH_USER_AGENT": "deepseek_user_agent",
    }
    for env_name, field in env_map.items():
        value = os.environ.get(env_name)
        if value:
            overrides[field] = value
    settings = get_settings().model_copy(update=overrides) if overrides else get_settings()
    model = create_model(temperature=0.2, settings=settings)

    shown = 0
    for kind in ("code", "figure"):
        atoms = [a for a in graph.atoms if a.kind == kind][: args.limit]
        print(f"\n===== {kind} ({len(atoms)} sampled) =====")
        for atom in atoms:
            context = context_for(atom, by_id, graph.edges)
            if kind == "code":
                prompt = _CODE_PROMPT.format(context=context, code=atom.text[:2000])
            else:
                prompt = _FIG_PROMPT.format(context=context, caption=atom.text)
            try:
                text, usage = await invoke_text(model, prompt)
                print(f"\n[{atom.atom_id}]")
                print(f"  上下文: {context[:200]}")
                print(f"  描述: {text.strip()}")
                print(f"  usage: {usage}")
            except Exception as exc:  # noqa: BLE001
                print(f"\n[{atom.atom_id}] LLM 调用失败: {type(exc).__name__}: {exc}")
                break
            shown += 1
    print(f"\n完成，共 {shown} 次调用。")


if __name__ == "__main__":
    asyncio.run(main())
