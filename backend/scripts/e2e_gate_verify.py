"""真实问答端点端到端验证：登录 → POST /api/ask，逐题打印门控分流结果。

验证 RETRIEVAL_GATE_ENABLED=true 后，6 个 LVGL 金标问题在正式链路里
被正确分流为 generated（直接答）或 clarification（澄清）。
"""

import io
import sys

import requests

BASE = "http://127.0.0.1:8000"
USERNAME = "e2e_test"
PASSWORD = "E2eTest@2026"

QUESTIONS = [
    "LVGL 无操作系统移植时，在定时器的周期回调函数里如何驱动 LVGL 的心跳节拍？",
    "如何启用 LVGL 官方提供的显示驱动和输入驱动模板文件？",
    "LVGL 如何给一个对象设置线条的颜色样式？",
    "LVGL 画布控件示例里如何创建用于自定义绘制的画布对象？",
    "LVGL 仪表盘控件示例程序的入口函数是什么？",
    "LVGL 无操作系统移植时，Middlewares 目录下各分组的文件夹结构是怎样的？",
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
        print(f"[login] FAILED status={r.status_code}: {r.text[:200]}")
        return
    token = r.json()["data"]["access_token"]
    print(f"[login] OK（token {len(token)} 字符）\n")

    headers = {"Authorization": f"Bearer {token}"}
    for i, q in enumerate(QUESTIONS, 1):
        r = requests.post(f"{BASE}/api/ask", json={"question": q}, headers=headers, timeout=180)
        body = r.json()
        data = body.get("data", body)
        status = data.get("status")
        gate = data.get("gate_action")
        reason = (data.get("gate_reason") or "")[:60]
        clars = data.get("clarifications") or []
        answer = (data.get("answer") or "")[:70].replace("\n", " ")
        print(f"[Q{i}] status={status} gate={gate}")
        if reason:
            print(f"      reason: {reason}")
        if clars:
            print(f"      clarifications({len(clars)}):")
            for c in clars:
                print(f"        - {c}")
        else:
            print(f"      answer: {answer}")
        print()


if __name__ == "__main__":
    main()
