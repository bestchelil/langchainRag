"""对账：找出「已软删但 Milvus 里仍有向量」的残留，可选自动清理。

用法：
    .venv\\Scripts\\python.exe -m backend.scripts.reconcile_milvus           # 只报告
    .venv\\Scripts\\python.exe -m backend.scripts.reconcile_milvus --apply   # 报告 + 清残留
"""

import sys

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.services.vector_store import get_milvus_client
from backend.db.models import TechnicalDocument
from backend.db.session import get_session_factory

# 一次 query 的上限；Milvus 单次 query 最大 16384，超过需分页（offset）
BATCH = 16384


def main() -> None:
    apply = "--apply" in sys.argv
    settings = get_settings()

    # 1) 活着 + 已软删的 document_id 集合（清扫过的墓碑行不在库里，天然查不到）
    with get_session_factory()() as session:
        known_ids = set(session.scalars(select(TechnicalDocument.id)).all())
        deleted_ids = set(
            session.scalars(
                select(TechnicalDocument.id).where(TechnicalDocument.deleted_at.is_not(None))
            ).all()
        )

    # 2) 全量拉 Milvus 里的 document_id
    client = get_milvus_client(settings.milvus_uri)
    rows = []
    offset = 0
    while True:
        page = client.query(
            collection_name=settings.milvus_collection,
            filter="",
            output_fields=["document_id"],
            limit=BATCH,
            offset=offset,
        )
        rows.extend(page)
        if len(page) < BATCH:
            break
        offset += len(page)

    # 3) 两种残留：已软删的向量 / 库里根本没有的孤儿向量（墓碑行已被清扫）
    residue_deleted: dict[str, int] = {}  # 已软删的向量
    residue_orphan: dict[str, int] = {}  # 孤儿向量

    for r in rows:
        did = r["document_id"]
        if did in deleted_ids:
            residue_deleted[did] = residue_deleted.get(did, 0) + 1
        elif did not in known_ids:
            residue_orphan[did] = residue_orphan.get(did, 0) + 1

    if not residue_deleted and not residue_orphan:
        print("Milvus 无残留 ✅")
        return

    for did, n in residue_deleted.items():
        print(f"[已软删残留] {did}: {n} 条")
    for did, n in residue_orphan.items():
        print(f"[孤儿向量] {did}: {n} 条")

    if not apply:
        print("\n这是 dry-run。加 --apply 清理以上残留。")
        return
    for did in {**residue_deleted, **residue_orphan}:
        client.delete(
            collection_name=settings.milvus_collection,
            filter=f'document_id == "{did}"',
        )
        print(f"已清理 {did}")


if __name__ == "__main__":
    main()
