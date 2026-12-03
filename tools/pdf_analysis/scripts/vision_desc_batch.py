"""小样本验证方案B：glm-5v-turbo 对内容图生成视觉描述，对比现有 caption。

取 N 张有题注的内容图（bbox 面积大、非 caption_missing），打印：
  现有 caption（索引里实际被向量化的文字） vs VLM 视觉描述（方案B 要补的文字）。
"""
import base64
import io
import json
import sys
from pathlib import Path

import requests

BASE = "http://47.238.252.61:8317/v1"
API_KEY = "sk-338d5b2b01a0c966e5d3750d6efad069508297c0df2b4b96561f8b989eb98a54"
MODEL = "glm-5v-turbo"
UA = "DeepSeek-Harness/1.0"
BUNDLE = Path("pdf_analysis/acceptance/multi/lvgl")


def vlm_describe(png_path: Path) -> str:
    b64 = base64.b64encode(png_path.read_bytes()).decode()
    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "用一句中文描述这张图展示的内容，突出关键信息（界面/电路/图表里出现的名称、编号、功能）。"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
        "max_tokens": 400,
    }
    r = requests.post(
        f"{BASE}/chat/completions", json=payload,
        headers={"Authorization": f"Bearer {API_KEY}", "User-Agent": UA}, timeout=120,
    )
    if r.status_code != 200:
        return f"[HTTP {r.status_code}] {r.text[:200]}"
    return r.json()["choices"][0]["message"]["content"].strip()


def area(bbox) -> float:
    x0, y0, x1, y1 = bbox
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _key(page, bbox):
    return (page, tuple(round(v, 1) for v in bbox))


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5

    from backend.app.services.structured_bundle import load_structured_bundle
    from backend.app.services.pdf_document_model import build_document_graph
    from backend.app.services.structured_ingest import _sha256

    pdf = Path("D:/Desktop/【正点原子】DNESP32S3开发板/LVGL开发指南_V1.5.pdf")
    blocks = load_structured_bundle(BUNDLE, preserve_captions=True)
    graph = build_document_graph(blocks, document_key=_sha256(pdf))

    els = json.loads((BUNDLE / "elements.json").read_text(encoding="utf-8"))["elements"]
    img_by_key = {
        _key(e["page"], e["bbox"]): e["file"]
        for e in els if e.get("type") == "image"
    }

    # 有题注、非 caption_missing、图片 bbox 大（内容图）的 figure
    cands = []
    for a in graph.atoms:
        if a.kind != "figure" or "caption_missing" in a.flags:
            continue
        loc = a.sources[0] if a.sources else None
        file = img_by_key.get(_key(loc.page, loc.bbox)) if loc else None
        if not file:
            continue
        png = BUNDLE / file
        if not png.exists() or png.stat().st_size > 800_000:
            continue
        cands.append((area(loc.bbox), a.text, png, loc.page))
    cands.sort(key=lambda c: c[0], reverse=True)

    for i, (_, caption, png, page) in enumerate(cands[:n], 1):
        desc = vlm_describe(png)
        print(f"===== 图 {i}  第{page}页  {png.stat().st_size}B  {png.name[:12]} =====")
        print(f"现有 caption: {caption}")
        print(f"VLM 描述:     {desc}")
        print()


if __name__ == "__main__":
    main()
