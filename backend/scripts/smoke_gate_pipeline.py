"""冒烟：验证澄清门控已接入正式问答链路（qa_service.ask_question）。

开启 retrieval_gate_enabled=True 后对 6 道金标题各问一次，观察：
  - 该直接答的题 → status=generated/retrieval_only，gate_action=answer；
  - 该澄清的题 → status=clarification，gate_action=clarify，clarifications 非空。
不碰索引，只读 live 库 + 真实 LLM（minimax 门控 + V4.1 Flash 澄清 + 主模型回答）。
"""
import asyncio

from backend.app.config import get_settings
from backend.app.services.qa_service import ask_question
from backend.db.session import get_session_factory

QUESTIONS = [
    ("Q1 心跳节拍", "LVGL 无操作系统移植时，在定时器的周期回调函数里如何驱动 LVGL 的心跳节拍？"),
    ("Q2 驱动模板", "如何启用 LVGL 官方提供的显示驱动和输入驱动模板文件？"),
    ("Q3 线条颜色", "LVGL 如何给一个对象设置线条的颜色样式？"),
    ("Q4 画布创建", "LVGL 画布控件示例里如何创建用于自定义绘制的画布对象？"),
    ("Q5 仪表盘入口", "LVGL 仪表盘控件示例程序的入口函数是什么？"),
    ("Q6 目录结构", "LVGL 无操作系统移植时，Middlewares 目录下各分组的文件夹结构是怎样的？"),
]


def main() -> None:
    settings = get_settings().model_copy(update={"retrieval_gate_enabled": True})
    with get_session_factory()() as session:
        for label, q in QUESTIONS:
            r = asyncio.run(ask_question(q, top_k=5, session=session, settings=settings))
            head = r["answer"][:36].replace("\n", " ")
            print(
                f"{label} status={r['status']} gate={r['gate_action']} "
                f"clars={len(r['clarifications'])} | {head}",
                flush=True,
            )


if __name__ == "__main__":
    main()
