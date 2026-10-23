"""语义检索冒烟：验证 Milvus 里的向量可被检索（下一阶段 /ask 的基础）。

用法：
  .venv\\Scripts\\python.exe -m backend.scripts.search_check "查询词" --top-k 5
"""

import argparse
import sys

from backend.app.services.vector_store import search_chunks


def main() -> None:
    # Windows 控制台默认 GBK，打印含 emoji 的正文会 UnicodeEncodeError，统一转 UTF-8。
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # 创建一个参数解析器对象
    parser = argparse.ArgumentParser(description="Milvus 语义检索冒烟")

    parser.add_argument("query")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    hits = search_chunks(args.query, top_k=args.top_k)
    if not hits:
        print("没有命中任何分块（先确认已执行入库）。")
        return
    for i, hit in enumerate(hits, 1):
        print(f"[{i}] score={hit['score']:.4f} doc={hit['document_id']} seq={hit['seq']}")
        print(f"    {hit['content'][:120]}")


if __name__ == "__main__":
    main()
