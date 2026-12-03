"""批量入库：切分 + 向量化（Milvus）所有 pending 文档。

用法（项目根目录）：
  .venv\\Scripts\\python.exe -m backend.scripts.index_documents
  .venv\\Scripts\\python.exe -m backend.scripts.index_documents <document_id>
  .venv\\Scripts\\python.exe -m backend.scripts.index_documents --status=failed
"""

import io
import sys

from sqlalchemy import select

from backend.app.services.processor import ProcessError, process_document_by_id
from backend.app.services.vector_store import VectorIndexError, index_document_by_id
from backend.db.models import DocumentStatus, TechnicalDocument
from backend.db.session import get_session_factory


def _select_documents(session, *, document_id=None, status=None):
    statement = select(TechnicalDocument).where(TechnicalDocument.deleted_at.is_(None))
    if document_id is not None:
        statement = statement.where(TechnicalDocument.id == document_id)
    elif status is not None:
        statement = statement.where(TechnicalDocument.status == status)
    else:
        statement = statement.where(TechnicalDocument.status == DocumentStatus.pending)
    return list(session.scalars(statement).all())


def main() -> None:
    # Windows 控制台默认 GBK，打印中文文件名会乱码，统一转 UTF-8。
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    status_arg = None

    for flag in sys.argv[1:]:
        if flag.startswith("--status="):
            status_arg = flag.split("=", 1)[1]

    with get_session_factory()() as session:
        if status_arg is not None:
            try:
                status = DocumentStatus(status_arg)
            except ValueError:
                print(f"未知状态: {status_arg}（可选 pending/ready/failed）")
                return
            docs = _select_documents(session, status=status)
        else:
            docs = _select_documents(session, document_id=args[0] if args else None)

        if not docs:
            print("没有需要入库的文档。")
            return

        ok = fail = 0
        for doc in docs:
            filename = doc.filename
            try:
                process_document_by_id(session, doc.id)
                result = index_document_by_id(session, doc.id)
                ok += 1
                print(
                    f"[ok]   {filename} -> ready, "
                    f"chunk_count={result.chunk_count}, index_version={result.index_version}"
                )
            except (ProcessError, VectorIndexError) as exc:
                fail += 1
                print(f"[fail] {filename}: {exc}")
        print(f"入库完成：成功 {ok}，失败 {fail}。")


if __name__ == "__main__":
    main()
