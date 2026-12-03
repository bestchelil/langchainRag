"""Explicit diagnostic parse; does not touch SQL, Milvus or live document state."""

import argparse
import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path

from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_grpc import load_protocol, parse_file


async def recognize(parsed):
    from langchain_core.messages import HumanMessage

    from backend.app.services.model_factory import create_model
    from backend.app.services.parse_vision import transcribe_images

    model = create_model(temperature=0.1, max_tokens=8000)

    async def invoke(content):
        response = await model.ainvoke([HumanMessage(content=content)])
        return response.text

    return await transcribe_images(parsed, invoke=invoke)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--address", required=True)
    parser.add_argument("--proto-dir", required=True, type=Path,
                        help="trusted WeKnora docreader/proto directory (executes generated code)")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--vision", action="store_true",
                        help="opt in to paid image transcription using configured model")
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--engine", choices=["builtin", "opendataloader", "markitdown"],
                        default="builtin")
    args = parser.parse_args()
    parsed = parse_file(
        args.address, args.source, protocol=load_protocol(args.proto_dir),
        tls=args.tls, timeout=args.timeout, token=os.environ.get("DOCREADER_AUTH_TOKEN", ""),
        engine=args.engine,
    )
    run = save_parse_artifact(args.output, parsed, engine=args.engine)
    print(f"Parse snapshot saved: {run}")
    if args.vision:
        transcripts = asyncio.run(recognize(parsed))
        pending = run / "vision.pending"
        pending.write_text(json.dumps({
            "status": "needs_review",
            "images": [asdict(item) for item in transcripts],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.rename(run / "vision.json")
        print("Image transcripts saved separately; review required")


if __name__ == "__main__":
    main()
