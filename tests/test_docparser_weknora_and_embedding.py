"""批量 OpenAICompatibleEmbeddings 与 WeKnora 风格多引擎 + gRPC 流式解析测试。"""

from __future__ import annotations

import json
from io import BytesIO
from urllib.error import HTTPError

import fitz
import pytest
from fastapi.testclient import TestClient

from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)
from backend.db.models import Role
from backend.docparser import (
    ParserConfig,
    ParserEngineRule,
    RemoteParserError,
    list_engines,
    normalize_html_tables,
    parse_document,
)
from backend.docparser.engines.pdf_local import classify_pdf_page
from backend.docparser.grpc_server import DocReaderServerConfig, create_grpc_server


class _FakeEmbedResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self._buf = BytesIO(self._raw)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def test_embeddings_batched_requests_and_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    batch_sizes: list[int] = []

    def _fake_urlopen(req, timeout: float = 60.0):
        _ = timeout
        body = json.loads(req.data.decode("utf-8"))
        inputs = body["input"]
        batch_sizes.append(len(inputs))
        rows = [
            {"index": i, "embedding": [float(len(text)), float(i)]}
            for i, text in enumerate(inputs)
        ]
        # 故意打乱顺序，验证按批次按 index 重新排序
        return _FakeEmbedResponse({"data": list(reversed(rows))})

    monkeypatch.setattr("backend.app.services.knowledge_embedding.urlopen", _fake_urlopen)

    client = OpenAICompatibleEmbeddings(
        base_url="https://embed.example/v1",
        api_key="sk-test",
        model="BAAI/bge-m3",
        batch_size=10,
    )
    assert client.embed_documents([]) == []
    assert batch_sizes == []

    texts = [f"chunk_{i}" for i in range(25)]
    vecs = client.embed_documents(texts)
    assert batch_sizes == [10, 10, 5]
    assert len(vecs) == 25
    assert vecs[0] == [float(len("chunk_0")), 0.0]
    assert vecs[24] == [float(len("chunk_24")), 4.0]

    def _fake_http_err(req, timeout: float = 60.0):
        _ = (req, timeout)
        raise HTTPError(
            url="https://embed.example/v1/embeddings",
            code=413,
            msg="Payload Too Large",
            hdrs=None,  # type: ignore[arg-type]
            fp=BytesIO(b'{"error":"batch too large"}'),
        )

    monkeypatch.setattr("backend.app.services.knowledge_embedding.urlopen", _fake_http_err)
    with pytest.raises(KnowledgeEmbeddingError, match="HTTP 413"):
        client.embed_documents(["hello"])


def test_normalize_html_tables() -> None:
    md = (
        "前文。\n\n"
        '<table style="width:100%"><tr><th align="left">姓名</th><th>分数</th></tr>'
        '<tr><td style="color:red">Alice</td><td>95</td></tr></table>\n\n'
        "```html\n<table><tr><td>keep</td></tr></table>\n```\n\n"
        '<table><tr><td rowspan="2" style="color:blue">A</td><td>B</td></tr>'
        "<tr><td>C</td></tr></table>"
    )
    out = normalize_html_tables(md)
    assert "| 姓名 | 分数 |" in out
    assert "| Alice | 95 |" in out
    assert "```html\n<table><tr><td>keep</td></tr></table>\n```" in out
    assert 'rowspan="2"' in out
    assert "style=" not in out


def test_pdf_per_page_routing_and_force_scanned() -> None:
    assert classify_pdf_page(0.02, 120) == "text"
    assert classify_pdf_page(0.65, 200) == "scanned"
    assert classify_pdf_page(0.15, 3) == "scanned"
    assert classify_pdf_page(0.0, 500, force_scanned=True) == "scanned"

    # 构造 2 页 PDF：第 1 页含文本，第 2 页以大尺寸位图为主
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text(
        (50, 80), "1.1 原生文本页内容足够长用于分类验证", fontsize=14, fontname="china-ss"
    )

    img_doc = fitz.open()
    ip = img_doc.new_page(width=200, height=200)
    ip.draw_rect(fitz.Rect(0, 0, 200, 200), color=(0, 0, 0), fill=(0.2, 0.4, 0.6))
    img_bytes = img_doc.tobytes()
    img_pix = img_doc[0].get_pixmap()
    png_bytes = img_pix.tobytes("png")
    img_doc.close()
    del img_bytes

    p2 = doc.new_page(width=595, height=842)
    p2.insert_image(fitz.Rect(10, 10, 585, 832), stream=png_bytes)
    pdf_bytes = doc.tobytes()
    doc.close()

    parsed = parse_document(pdf_bytes, filename="hybrid.pdf", config=ParserConfig(engine="local"))
    assert parsed.metadata["text_page_count"] == "1"
    assert parsed.metadata["scanned_page_count"] == "1"
    assert parsed.metadata["image_source_type"] == "scanned_pdf"
    assert "hybrid_page_2.jpg" in parsed.markdown
    assert any(img.filename == "hybrid_page_2.jpg" for img in parsed.images)

    forced = parse_document(
        pdf_bytes,
        filename="hybrid.pdf",
        config=ParserConfig(engine="local", pdf_force_scanned=True),
    )
    assert forced.metadata["scanned_page_count"] == "2"
    assert forced.metadata["text_page_count"] == "0"
    assert len(forced.images) == 2


def test_multi_engine_routing_simple_rules_and_http(monkeypatch: pytest.MonkeyPatch) -> None:
    # 简单格式：CSV 与 JSON
    csv_doc = parse_document(
        b"name,score\nAlice,98\n",
        filename="scores.csv",
        config=ParserConfig(engine="simple"),
    )
    assert csv_doc.metadata["engine"] == "simple"
    assert "| name | score |" in csv_doc.markdown
    assert "| Alice | 98 |" in csv_doc.markdown

    json_doc = parse_document(
        b'{"ok":true,"n":1}',
        filename="meta.json",
        config=ParserConfig(engine="simple"),
    )
    assert "```json" in json_doc.markdown

    # 即使配置了 docreader_address，ParserEngineRule 仍将 .md 路由至 simple 引擎
    rule_cfg = ParserConfig(
        engine="auto",
        docreader_address="127.0.0.1:59998",
        docreader_proto_dir="backend/proto/docreader",
        parser_engine_rules=(ParserEngineRule(file_types=("txt",), engine="local"),),
    )
    txt_doc = parse_document(b"hello rule", filename="note.txt", config=rule_cfg)
    assert txt_doc.metadata["engine"] == "local-text"

    # 模拟 PaddleOCR-VL HTTP 响应
    def _fake_paddle_http(
        url: str, *, method: str = "GET", body=None, headers=None, timeout: float = 120.0
    ):
        _ = (url, method, body, headers, timeout)
        return {
            "result": {
                "layoutParsingResults": [
                    {
                        "markdown": {
                            "text": "<table><tr><th>A</th></tr><tr><td>1</td></tr></table>",
                            "images": {},
                        }
                    }
                ]
            }
        }

    monkeypatch.setattr("backend.docparser.engines.http_remote._http_json", _fake_paddle_http)
    paddle_doc = parse_document(
        b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF",
        filename="scan.pdf",
        config=ParserConfig(
            engine="paddleocr_vl",
            engine_overrides={"paddleocr_vl_endpoint": "http://127.0.0.1:18080"},
        ),
    )
    assert paddle_doc.metadata["engine"] == "paddleocr_vl"
    assert "| A |" in paddle_doc.markdown

    with pytest.raises(RemoteParserError, match="未配置"):
        parse_document(
            b"%PDF-1.4\n%%EOF",
            filename="x.pdf",
            config=ParserConfig(engine="mineru"),
        )


def test_python_grpc_docreader_streaming_roundtrip() -> None:
    server, port = create_grpc_server(
        DocReaderServerConfig(host="127.0.0.1", port=0, max_workers=2)
    )
    server.start()
    try:
        cfg = ParserConfig(
            engine="builtin",
            docreader_address=f"127.0.0.1:{port}",
            docreader_proto_dir="backend/proto/docreader",
            docreader_timeout=10.0,
        )

        # 构造仅含扫描图的 1 页 PDF，验证 ReadStream 图片帧的懒加载发送
        img_doc = fitz.open()
        ip = img_doc.new_page(width=200, height=200)
        ip.draw_rect(fitz.Rect(0, 0, 200, 200), color=(1, 0, 0), fill=(1, 0, 0))
        png_bytes = img_doc[0].get_pixmap().tobytes("png")
        img_doc.close()

        pdf = fitz.open()
        page = pdf.new_page(width=400, height=400)
        page.insert_image(fitz.Rect(5, 5, 395, 395), stream=png_bytes)
        pdf_bytes = pdf.tobytes()
        pdf.close()

        doc = parse_document(pdf_bytes, filename="remote_scan.pdf", config=cfg)
        assert doc.metadata["engine"] == "docreader:builtin"
        assert doc.metadata["scanned_page_count"] == "1"
        assert len(doc.images) == 1
        assert doc.images[0].mime_type == "image/jpeg"
        assert doc.images[0].filename == "remote_scan_page_1.jpg"

        engines = list_engines(cfg)
        names = {e.name: e for e in engines}
        assert names["builtin"].available is True
        assert names["simple"].available is True
        assert names["mineru"].available is False
    finally:
        server.stop(0).wait()


def test_api_list_parser_engines_and_patch_rules(client: TestClient, user_factory) -> None:
    _, headers = user_factory("dp_api_user", role=Role.uploader)
    resp = client.get("/api/knowledge-bases/parser-engines", headers=headers)
    assert resp.status_code == 200
    engines = {item["name"]: item for item in resp.json()}
    assert "builtin" in engines
    assert "local" in engines
    assert "mineru" in engines

    kb = client.post("/api/knowledge-bases", json={"name": "rules-kb"}, headers=headers).json()
    patch_resp = client.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={
            "chunk_config": {
                "parser_engine_rules": [{"file_types": ["pdf"], "engine": "local"}]
            }
        },
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["chunk_config"]["parser_engine_rules"] == [
        {"file_types": ["pdf"], "engine": "local"}
    ]
