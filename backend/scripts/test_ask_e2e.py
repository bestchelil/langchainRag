"""端到端验证：混合检索 + LLM 生成（直连函数，绕过 HTTP/auth）。"""

import asyncio
import io
import sys

from backend.app.config import get_settings
from backend.app.services.qa_service import ask_question
from backend.db.session import get_session_factory


async def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings = get_settings()
    print(f"模型端点: {settings.deepseek_base_url}")
    print(f"模型名: {settings.deepseek_model}")
    factory = get_session_factory()

    questions = [
        "粤港澳大湾区数据特区建设提出，到2027年底要打造多少个可复制、可推广的数据跨境重点场景？",
    ]

    with factory() as session:
        for q in questions:
            print("=" * 70)
            print(f"问题：{q}")
            result = await ask_question(q, session=session, settings=settings)
            print("-" * 70)
            print("回答：")
            print(result["answer"])
            print("-" * 70)
            print(
                f"命中 {len(result['sources'])} 个子块 / "
                f"{len(result['context_blocks'])} 个父块 / "
                f"{result['context_chars']}/{result['budget_chars']} 字符"
            )
            print("来源（top5）：")
            for s in result["sources"][:5]:
                print(
                    f"  - [{s.get('filename')}] 父块#{s.get('parent_seq')} rrf={s.get('rrf_score')}"
                )


if __name__ == "__main__":
    asyncio.run(main())
