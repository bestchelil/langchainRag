"""Merge the original 4-doc gold with the 5 new-doc gold into one full-corpus gold set."""
import json
from pathlib import Path

base = Path("pdf_analysis/acceptance")
old = json.loads((base / "multi_gold.json").read_text(encoding="utf-8"))
new = json.loads((base / "new_docs_gold.json").read_text(encoding="utf-8"))
merged = old + new
target = base / "full_gold.json"
target.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
pos = sum(bool(q["evidence"]) for q in merged)
neg = sum(not q["evidence"] for q in merged)
print(f"merged {len(merged)} questions ({pos} positives, {neg} negatives) -> {target}")
