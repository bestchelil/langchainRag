"""三方一致性对账与安全清理运维脚本（MySQL + 本地资产目录 + 隔离 Milvus）。

用法（从项目根目录执行）：
  python -m backend.scripts.reconcile_kb --dry-run
  python -m backend.scripts.reconcile_kb --repair --kb-id <kb_id> --stale-minutes 60
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from backend.app.config import get_settings
from backend.app.services.reconcile import (
    ReconcileReport,
    reconcile_assets,
    reconcile_graph,
    reconcile_stale_sources,
    reconcile_vectors,
    run_reconciliation,
)
from backend.db.session import get_session_factory

__all__ = [
    "ReconcileReport",
    "reconcile_assets",
    "reconcile_graph",
    "reconcile_stale_sources",
    "reconcile_vectors",
    "run_reconciliation",
    "main",
]


def _format_text_report(report: ReconcileReport) -> str:
    lines = [
        f"=== 知识库三方一致性对账报告 ({report.mode}) ===",
        f"检查时间: {report.checked_at}",
        f"范围 KB: {report.scope_kb_id or '<ALL>'}",
        f"发现问题总数: {report.total_issues}",
        "",
        "[1] 隔离 Milvus 向量:",
        f"  状态={report.vectors.get('status')} 扫描={report.vectors.get('scanned', 0)} "
        f"孤立向量={len(report.vectors.get('orphan_ids', []))} "
        f"过期代数={len(report.vectors.get('stale_generation_ids', []))} "
        f"已清理={report.vectors.get('deleted_count', 0)}",
        "[2] 知识图谱 (MySQL):",
        f"  孤立实体证据={len(report.graph.get('orphan_entity_evidences', []))} "
        f"孤立关系证据={len(report.graph.get('orphan_relation_evidences', []))} "
        f"孤立边={len(report.graph.get('orphan_relations', []))} "
        f"孤立节点={len(report.graph.get('orphan_entities', []))}",
        "[3] 本地资产目录 (kb_asset_dir):",
        f"  扫描目录={report.assets.get('scanned_dirs', 0)} "
        f"孤立KB目录={len(report.assets.get('orphan_kb_dirs', []))} "
        f"孤立来源目录={len(report.assets.get('orphan_source_dirs', []))} "
        f"已清理目录={report.assets.get('deleted_dirs', 0)}",
        "[4] 超时卡死来源:",
        f"  卡死状态来源={len(report.stale_sources.get('stuck_source_ids', []))} "
        f"卡死图谱来源={len(report.stale_sources.get('stuck_graph_source_ids', []))} "
        f"已收敛={report.stale_sources.get('marked_failed_count', 0)} "
        f"持锁跳过={len(report.stale_sources.get('skipped_busy_ids', []))}",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="只读巡检报告（默认）",
    )
    mode_group.add_argument(
        "--repair",
        action="store_true",
        help="执行安全清理与卡死状态收敛",
    )
    parser.add_argument("--kb-id", default=None, help="仅对账指定知识库 ID")
    parser.add_argument("--stale-minutes", type=int, default=60, help="判定卡死状态的分钟阈值")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="dry-run 发现不一致时以退出码 2 返回",
    )
    args = parser.parse_args(argv)

    repair = bool(args.repair)
    settings = get_settings()
    with get_session_factory()() as session:
        report = run_reconciliation(
            session,
            settings=settings,
            kb_id=args.kb_id,
            stale_minutes=args.stale_minutes,
            repair=repair,
        )

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(_format_text_report(report))

    if not repair and args.strict and report.total_issues > 0:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
