"""探针：验证 CPA 网关的 glm-5v-turbo 能否对渲染出的图片生成中文视觉描述。

取一张内容图 → base64 → OpenAI vision 格式请求 → 打印描述。
"""
import base64
import json
import sys
import io
from pathlib import Path

import requests

BASE = "http://47.238.252.61:8317/v1"
API_KEY = "sk-338d5b2b01a0c966e5d3750d6efad069508297c0df2b4b96561f8b989eb98a54"
MODEL = "glm-5v-turbo"
UA = "DeepSeek-Harness/1.0"


def describe(image_path: Path, prompt: str) -> str:
    b64 = base64.b64encode(image_path.read_bytes()).decode()
    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
        "max_tokens": 500,
    }
    r = requests.post(
        f"{BASE}/chat/completions", json=payload,
        headers={"Authorization": f"Bearer {API_KEY}", "User-Agent": UA},
        timeout=120,
    )
    if r.status_code != 200:
        return f"[HTTP {r.status_code}] {r.text[:300]}"
    return r.json()["choices"][0]["message"]["content"]


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    img = Path("pdf_analysis/acceptance/multi/lvgl/images/a7160910fab01f7fb7708bba21024b83e3113e056a344ad112b51cbbb45c35ad.png")
    print(f"image: {img} ({img.stat().st_size} bytes)")
    for prompt in [
        "用一句中文描述这张图展示的内容，突出关键信息（如界面/电路/图表里出现的名称、编号、功能）。",
    ]:
        print("PROMPT:", prompt)
        print("RESULT:", describe(img, prompt))
        print()


if __name__ == "__main__":
    main()
