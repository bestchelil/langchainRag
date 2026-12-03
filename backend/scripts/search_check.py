"""混合检索冒烟：走完整编排（双路召回 → RRF 融合 → 父块展开 → 预算合并）。

用法：
  .venv\\Scripts\\python.exe -m backend.scripts.search_check "查询词" --top-k 5
"""

import argparse
import io
import sys

from backend.app.services.retrieval_service import hybrid_retrieve
from backend.db.session import get_session_factory


def main() -> None:
    # Windows 控制台默认 GBK，打印含 emoji 的正文会 UnicodeEncodeError，统一转 UTF-8。
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="父子块混合检索冒烟")
    parser.add_argument("query")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    with get_session_factory()() as session:
        result = hybrid_retrieve(session, args.query, top_k=args.top_k)
        if not result.sources:
            print("没有命中任何子块（先确认已按父子块重新入库）。")
            return
        for s in result.sources:
            print(
                f"#{s['rank']} rrf={s['rrf_score']:.4f} "
                f"dense={s['dense_score']}#{s['dense_rank']} "
                f"sparse={s['sparse_score']}#{s['sparse_rank']} "
                f"parent#{s['parent_seq']} child#{s['seq']}: {s['content'][:40]}…"
            )
        print(
            f"context {result.context_chars}/{result.budget_chars} 字符，"
            f"{len(result.context_blocks)} 个父块"
        )


if __name__ == "__main__":
    main()
