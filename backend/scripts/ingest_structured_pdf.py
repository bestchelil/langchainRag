"""Validate a structured PDF bundle or explicitly publish it to the configured stores."""

import argparse
import json
from collections import Counter
from pathlib import Path

from backend.app.services.processor import DocumentBusyError, ProcessError
from backend.app.services.structured_ingest import (
    CHUNK_RULE_VERSION,
    CHUNK_RULE_VERSIONS,
    ingest_structured_pdf,
    plan_structured_pdf,
)
from backend.app.services.vector_store import VectorIndexError
from backend.db.session import get_session_factory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--child-budget", type=int, default=512, help="estimated input units")
    parser.add_argument("--rule-version", choices=CHUNK_RULE_VERSIONS, default=CHUNK_RULE_VERSION)
    parser.add_argument(
        "--overlap", type=int,
        help="v2: shared parent atoms (0 or 1, default 1); v1: prose characters (default 0)",
    )
    parser.add_argument("--write", action="store_true",
                        help="use the configured database and index")
    parser.add_argument("--replace", action="store_true", help="allow replacing an existing index")
    parser.add_argument("--enrichment", type=Path,
                        help="方案A enrichment.json（atom_id -> 描述），仅 structured-v2")
    args = parser.parse_args()
    if args.replace and not args.write:
        parser.error("--replace requires --write")
    options = {"child_budget": args.child_budget, "overlap": args.overlap,
               "rule_version": args.rule_version, "enrichment": args.enrichment}
    try:
        if args.write:
            with get_session_factory()() as session:
                result = ingest_structured_pdf(
                    session, args.pdf, args.bundle, replace_existing=args.replace, **options,
                )
                print(json.dumps({"document_id": result.id, "status": result.status,
                                  "children": result.chunk_count, "version": result.index_version}))
            return
        pdf_sha, bundle_sha, parents, assets = plan_structured_pdf(args.pdf, args.bundle, **options)
        summary = {
            "mode": "dry-run",
            "rule_version": args.rule_version,
            "pdf_sha256": pdf_sha,
            "normalized_bundle_sha256": bundle_sha,
            "parents": len(parents),
            "children": sum(len(p.children) for p in parents),
            "parent_types": Counter(p.block_type for p in parents),
            "child_strategies": Counter(
                c.source_metadata["strategy"] for p in parents for c in p.children
            ),
            "assets": len(assets),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except (ValueError, OSError, ProcessError, DocumentBusyError, VectorIndexError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
