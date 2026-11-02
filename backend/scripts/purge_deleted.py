"""物理清除软删除超过保留期的墓碑行（含分块与磁盘文件）。

用法（项目根目录）：
    .venv\\Scripts\\python.exe -m backend.scripts.purge_deleted            # dry-run，只打印
    .venv\\Scripts\\python.exe -m backend.scripts.purge_deleted --apply    # 真删

设计要点：
- 默认只清 deleted_at 早于 7 天前的墓碑；当前软删时已移除文件，无法恢复。
- 物理删除前必须成功清理 Milvus；失败则保留墓碑供重试/对账。
- 逐文档提交并写 audit_log；手动全量清扫请使用管理员 API。
"""

import logging
import sys

from backend.app.services.purge_service import DEFAULT_RETAIN_DAYS, deleted_documents_query
from backend.app.services.purge_service import (
    purge_deleted_documents as purge_tombstones,
)
from backend.db.session import get_session_factory

RETAIN_DAYS = DEFAULT_RETAIN_DAYS


def purge_deleted_documents(*, retain_days: int = RETAIN_DAYS, apply: bool = False) -> int:
    """Scheduled purge retains seven days; dry-run never changes data."""
    with get_session_factory()() as session:
        rows = list(session.scalars(deleted_documents_query(retain_days=retain_days)).all())
        if not apply:
            for document_id in rows:
                print(f"发现 {document_id}")
            if rows:
                print(f"\n共 {len(rows)} 行待清（dry-run）。确认无误后加 --apply 真删。")
            return 0
        return purge_tombstones(session, retain_days=retain_days)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    purge_deleted_documents(apply="--apply" in sys.argv)


if __name__ == "__main__":
    main()
