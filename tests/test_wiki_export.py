import asyncio
import json

from backend.scripts import generate_wiki_drafts as command


def test_export_uses_model_adapter_and_never_uses_title_as_path(tmp_path, monkeypatch):
    replies = iter([
        '[{"title":"../../RAG","page_type":"concept","chunk_ids":["c1"]}]',
        "# Draft\nGrounded content",
    ])
    monkeypatch.setattr(command, "create_model", lambda **kwargs: object())

    async def invoke(model, prompt):
        return next(replies), {}

    monkeypatch.setattr(command, "invoke_text", invoke)
    source = tmp_path / "evidence.json"
    source.write_text(json.dumps([{
        "chunk_id": "c1", "document_id": "d1", "knowledge_base_id": "kb1",
        "content": "source content",
    }]), encoding="utf-8")
    run = asyncio.run(command.export_drafts(source, tmp_path / "output", "kb1"))
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "needs_review"
    assert manifest["drafts"][0]["title"] == "../../RAG"
    assert manifest["drafts"][0]["file"] == "draft-0000.md"
    assert manifest["drafts"][0]["evidence"] == [{"chunk_id": "c1", "document_id": "d1"}]
    assert (run / "draft-0000.md").read_text(encoding="utf-8").startswith("# Draft")
