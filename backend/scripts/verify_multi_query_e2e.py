"""快速 e2e 验证 Multi-Query 接入后正式链路正常：登录 → POST /api/ask。

验证 gate 关闭后不再返回 clarification，而是走 Multi-Query 扩充检索 → 生成答案。
"""
import io
import sys

import requests

BASE = "http://127.0.0.1:8000"
USERNAME = "e2e_test"
PASSWORD = "E2eTest@2026"

QUESTIONS = [
    "LVGL 无操作系统移植时，在定时器的周期回调函数里如何驱动 LVGL 的心跳节拍？",
    "LVGL 仪表盘控件示例程序的入口函数是什么？",
]


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    r = requests.post(
        f"{BASE}/api/auth/token",
        data={"username": USERNAME, "password": PASSWORD},
        timeout=30,
    )
    if r.status_code != 200:
        print(f"[login] FAILED {r.status_code}: {r.text[:200]}")
        return
    token = r.json()["data"]["access_token"]
    print(f"[login] OK\n")

    headers = {"Authorization": f"Bearer {token}"}
    for i, q in enumerate(QUESTIONS, 1):
        r = requests.post(f"{BASE}/api/ask", json={"question": q}, headers=headers, timeout=180)
        data = r.json().get("data", r.json())
        status = data.get("status")
        gate = data.get("gate_action")
        clars = data.get("clarifications") or []
        answer = (data.get("answer") or "").replace("\n", " ")
        print(f"[Q{i}] status={status} gate={gate} clarifications={len(clars)}")
        print(f"      answer: {answer[:140]}")
        print()


if __name__ == "__main__":
    main()
