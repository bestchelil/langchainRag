# -*- coding: utf-8 -*-
"""方案B：为 figure 原子生成「视觉描述」（glm-5v-turbo 看图），写入 enrichment.json。

复用方案A 的 enrichment.json schema（document_key + descriptions{atom_id:{text,kind}}），
ingest 侧无需改动：描述作为 ai_description 子块入库。

与 build_enrichment.py 的区别：输入是图片像素（渲染 PNG），不是 caption 文字。
端点默认取 CPA 网关的 glm-5v-turbo（多模态）。

用法:
  ./.venv/Scripts/python.exe pdf_analysis/scripts/build_vision_enrichment.py \
      --pdf <pdf> --bundle <bundle> --out <enrichment.json> \
      [--limit N] [--base-url URL] [--api-key KEY] [--model glm-5v-turbo] [--delay 0.5]
"""
import argparse
import base64
import hashlib
import io
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.pdf_document_model import build_document_graph

_BASE = "http://47.238.252.61:8317/v1"
_API_KEY = "sk-338d5b2b01a0c966e5d3750d6efad069508297c0df2b4b96561f8b989eb98a54"
_MODEL = "glm-5v-turbo"
_UA = "DeepSeek-Harness/1.0"

_PROMPT = "一句话概括这张图的内容和用途，保留图中可见的名称或功能关键词。"


def sha256_file(path: Path) -> str:
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def area(bbox) -> float:
    x0, y0, x1, y1 = bbox
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _key(page, bbox):
    return (page, tuple(round(v, 1) for v in bbox))


def vlm_describe(png_path: Path, base_url: str, api_key: str, model: str, ua: str, retries: int = 3) -> str:
    b64 = base64.b64encode(png_path.read_bytes()).decode()
    suffix = png_path.suffix.lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": _PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
        "max_tokens": 800,
    }
    last = None
    for attempt in range(retries):
        r = requests.post(
            f"{base_url.rstrip('/')}/chat/completions", json=payload,
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": ua}, timeout=120,
        )
        if r.status_code in (429, 502) and attempt < retries - 1:
            last = r
            wait = 65 if r.status_code == 429 else 30
            print(f"      HTTP {r.status_code} 暂时不可用，等待 {wait}s 后重试（{attempt + 1}/{retries}）", flush=True)
            time.sleep(wait)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        msg = r.json()["choices"][0]["message"]
        content = (msg.get("content") or "").strip()
        if not content:
            # glm-5v-turbo 也是 reasoning 模型，reasoning 可能吃光 max_tokens 导致 content 空。
            # 对 content 空也重试一次：reasoning 有时第二次就出 content。
            if attempt < retries - 1:
                print(f"      content 空，重试（{attempt + 1}/{retries}）", flush=True)
                time.sleep(10)
                continue
            raise RuntimeError(f"content 空（reasoning 可能吃光 max_tokens）: {json.dumps(msg, ensure_ascii=False)[:200]}")
        return content
    raise RuntimeError(f"HTTP {getattr(last, 'status_code', '?')} 重试 {retries} 次仍失败: {getattr(last, 'text', '')[:200]}")


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张图（按 bbox 面积降序）")
    ap.add_argument("--base-url", default=_BASE)
    ap.add_argument("--api-key", default=_API_KEY)
    ap.add_argument("--model", default=_MODEL)
    ap.add_argument("--user-agent", default=_UA)
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--include-missing", action="store_true",
                    help="也处理 caption_missing 的无题注装饰图（默认跳过）")
    args = ap.parse_args()

    document_key = sha256_file(args.pdf)
    blocks = load_structured_bundle(args.bundle, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=document_key)

    els = json.loads((args.bundle / "elements.json").read_text(encoding="utf-8"))["elements"]
    img_by_key = {
        _key(e["page"], e["bbox"]): e["file"]
        for e in els if e.get("type") == "image"
    }

    cands = []  # (area, atom, png_path)
    for a in graph.atoms:
        if a.kind != "figure":
            continue
        if "caption_missing" in a.flags and not args.include_missing:
            continue
        loc = a.sources[0] if a.sources else None
        file = img_by_key.get(_key(loc.page, loc.bbox)) if loc else None
        if not file:
            continue
        png = args.bundle / file
        if not png.exists():
            continue
        cands.append((area(loc.bbox), a, png))
    cands.sort(key=lambda c: c[0], reverse=True)
    if args.limit:
        cands = cands[: args.limit]

    out: dict = {"model": args.model, "document_key": document_key, "descriptions": {}}
    if args.out.exists():
        try:
            existing = json.loads(args.out.read_text(encoding="utf-8"))
            out["descriptions"].update(existing.get("descriptions", {}))
        except (json.JSONDecodeError, OSError):
            pass

    pending = [c for c in cands if c[1].atom_id not in out["descriptions"]]
    print(f"待生成 {len(pending)} 条视觉描述（共 {len(cands)} 张候选图）", flush=True)
    failed = 0
    for i, (_, atom, png) in enumerate(pending, 1):
        try:
            desc = vlm_describe(png, args.base_url, args.api_key, args.model, args.user_agent)
            if desc.strip():
                out["descriptions"][atom.atom_id] = {"text": desc.strip(), "kind": "figure"}
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  [{i}/{len(pending)}] 失败 {atom.atom_id[:16]} ({png.name[:10]}): {type(exc).__name__}: {exc}", flush=True)
        if i % 5 == 0 or i == len(pending):
            print(f"  [{i}/{len(pending)}] 完成（失败 {failed}）", flush=True)
        if args.delay:
            time.sleep(args.delay)
        # 增量保存：每张图都落盘，中断/休眠后续跑能跳过已生成，不丢进度。
        tmp = args.out.with_suffix(args.out.suffix + ".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(args.out)

    print(f"完成: 总 {len(cands)}，生成 {len(out['descriptions'])}，失败 {failed} → {args.out}", flush=True)


if __name__ == "__main__":
    main()
