"""HTTP 端到端验证：登录 → POST /api/ask（真实走 FastAPI + auth + 检索 + LLM）。"""

import io
import sys

import requests

BASE = "http://127.0.0.1:8000"
USERNAME = "e2e_test"
PASSWORD = "E2eTest@2026"
QUESTION = "粤港澳大湾区数据特区建设提出，到2027年底要打造多少个可复制、可推广的数据跨境重点场景？"


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    # 1. 登录换取 token
    r = requests.post(
        f"{BASE}/api/auth/token",
        data={"username": USERNAME, "password": PASSWORD},
        timeout=30,
    )
    print(f"[login] status={r.status_code}")
    if r.status_code != 200:
        print(r.text)
        return
    token = r.json()["data"]["access_token"]
    print(f"[login] 获取 token 成功（{len(token)} 字符）")

    # 2. 调用 /api/ask
    r = requests.post(
        f"{BASE}/api/ask",
        json={"question": QUESTION},
        headers={"Authorization": f"Bearer {token}"},
        timeout=120,
    )
    print(f"[ask] status={r.status_code}")
    body = r.json()
    data = body.get("data", body)
    print("-" * 70)
    print("回答：")
    print(data.get("answer"))
    print("-" * 70)
    ctx = data.get("context_blocks") or []
    srcs = data.get("sources") or []
    print(
        f"命中 {len(srcs)} 个子块 / {len(ctx)} 个父块 / "
        f"{data.get('context_chars')}/{data.get('budget_chars')} 字符"
    )
    print("来源（top5）：")
    for s in srcs[:5]:
        print(f"  - [{s.get('filename')}] 父块#{s.get('parent_seq')} rrf={s.get('rrf_score')}")


if __name__ == "__main__":
    main()
