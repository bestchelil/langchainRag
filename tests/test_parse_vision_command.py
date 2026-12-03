import asyncio

from langchain_core.messages import AIMessage, HumanMessage

from backend.app.services.weknora_reader import ParsedDocument, ParsedImage
from backend.scripts.parse_weknora import recognize


def test_command_sends_human_multimodal_message(monkeypatch):
    calls = []

    class Model:
        async def ainvoke(self, messages):
            calls.extend(messages)
            return AIMessage(content="recognized page")

    monkeypatch.setattr(
        "backend.app.services.model_factory.create_model", lambda **kwargs: Model(),
    )
    parsed = ParsedDocument("raw", {}, (), (
        ParsedImage("page", "page", "image/png", "", b"png"),
    ))
    result = asyncio.run(recognize(parsed))
    assert isinstance(calls[0], HumanMessage)
    assert calls[0].content[1]["type"] == "image_url"
    assert result[0].text == "recognized page"
