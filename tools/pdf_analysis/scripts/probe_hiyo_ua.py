# -*- coding: utf-8 -*-
"""验证 init_chat_model 能否带自定义 User-Agent 命中 free.hiyo.top（只读，不写索引）。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage

BASE_URL = "https://free.hiyo.top/v1"
API_KEY = "sk-9772d4ca9970e5b5d4f110c8f42b7a3040598cccdf7d10030e1926647aad0bee"
MODEL = "deepseek-v4.1-flash"


async def try_ua(name: str, headers: dict):
    model = init_chat_model(
        model_provider="openai",
        model=MODEL,
        api_key=API_KEY,
        base_url=BASE_URL,
        temperature=0.2,
        default_headers=headers,
    )
    resp = await model.ainvoke(["只回复两个字：成功"])
    text = resp.text if isinstance(resp, AIMessage) else str(resp)
    print(f"[{name}] -> {text.strip()[:120]}")


async def main():
    for name, headers in [
        ("no-ua", {}),
        ("opencode", {"User-Agent": "opencode/1.0"}),
        ("harness", {"User-Agent": "DeepSeek-Harness/1.0"}),
    ]:
        try:
            await try_ua(name, headers)
        except Exception as exc:  # noqa: BLE001
            print(f"[{name}] FAILED: {type(exc).__name__}: {str(exc)[:200]}")


if __name__ == "__main__":
    asyncio.run(main())
