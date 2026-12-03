"""Opt-in model-backed Wiki draft export from explicit, authorized evidence JSON.

Does not publish pages or access SQL/Milvus. Running this command incurs model
usage. Input must be prepared by an authorized operator, never arbitrary users.
"""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

from backend.app.services.model_factory import create_model, invoke_text
from backend.app.services.wiki_evidence import WikiEvidence
from backend.app.services.wiki_generate import generate_drafts


async def export_drafts(source: Path, output: Path, knowledge_base_id: str) -> Path:
    objects = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(objects, list):
        raise ValueError("evidence JSON must be an array")
    evidence = [WikiEvidence(**item) for item in objects]
    model = create_model(temperature=0.1, max_tokens=8000)

    async def generate(prompt: str) -> str:
        text, _usage = await invoke_text(model, prompt)
        return text

    drafts = await generate_drafts(
        evidence, knowledge_base_id=knowledge_base_id, generate=generate,
    )
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    run = output / uuid4().hex
    run.mkdir()
    records = []
    for index, draft in enumerate(drafts):
        filename = f"draft-{index:04d}.md"
        (run / filename).write_text(draft.content, encoding="utf-8")
        records.append({
            "title": draft.topic.title, "page_type": draft.topic.page_type,
            "aliases": list(draft.topic.aliases), "file": filename,
            "evidence": [{"chunk_id": item.chunk_id, "document_id": item.document_id}
                         for item in draft.topic.evidence],
        })
    manifest = {"status": "needs_review", "knowledge_base_id": knowledge_base_id,
                "drafts": records}
    pending = run / "manifest.pending"
    pending.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.rename(run / "manifest.json")
    return run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--knowledge-base-id", required=True)
    args = parser.parse_args()
    print(asyncio.run(export_drafts(args.source, args.output, args.knowledge_base_id)))


if __name__ == "__main__":
    main()
