"""Phase 1 独立文档解析组件 docparser 单元测试与集成验证。"""

from __future__ import annotations

import ast
import io
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import fitz
import pytest
from docx import Document as DocxDocument
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.services.ingestion.pipeline import build_parser_config, ingest_kb_document
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.docparser import (
    DocumentTooLargeError,
    InvalidDocumentError,
    ParsedDocument,
    ParserConfig,
    RemoteParserError,
    UnsupportedFormatError,
    parse_document,
    parse_file,
)
from backend.docparser.engines.docreader_grpc import decode_read_stream
from tests.conftest import make_test_settings


@dataclass
class _FakeMeta:
    error: str = ""
    markdown_content: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    source_blocks: list[Any] = field(default_factory=list)


@dataclass
class _FakeImage:
    original_ref: str = ""
    bytes: bytes = b""
    mime_type: str = "image/png"


class _FakeFrame:
    def __init__(self, kind: str | None, payload: Any) -> None:
        self._kind = kind
        self.meta = payload if kind == "meta" else _FakeMeta()
        self.image = payload if kind == "image" else _FakeImage()

    def WhichOneof(self, name: str) -> str | None:
        return self._kind


def _make_png_bytes() -> bytes:
    """生成最小合法 1x1 PNG 字节流。"""
    doc = fitz.open()
    page = doc.new_page(width=20, height=20)
    page.draw_rect(fitz.Rect(2, 2, 18, 18), color=(0, 0, 1), fill=(0, 0, 1))
    pix = page.get_pixmap()
    data = pix.tobytes("png")
    doc.close()
    return data


def _make_pdf_bytes() -> bytes:
    """生成含标题、正文、等宽代码与内嵌图片的测试 PDF。"""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 70), "1.1 系统架构", fontsize=16, fontname="china-ss")
    page.insert_text(
        (50, 110),
        "这是用于验证本地 PDF 版面与 Span 对齐的正文段落。",
        fontsize=11,
        fontname="china-ss",
    )
    page.insert_text(
        (50, 150),
        "def hello_world():\n    return 42",
        fontsize=10,
        fontname="cour",
    )
    png_bytes = _make_png_bytes()
    page.insert_image(fitz.Rect(50, 200, 120, 270), stream=png_bytes)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def _make_docx_bytes() -> bytes:
    buf = io.BytesIO()
    d = DocxDocument()
    d.add_heading("第一章 概述", level=1)
    d.add_paragraph("这是 DOCX 正文段落。")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = "说明"
    table.cell(1, 0).text = "id"
    table.cell(1, 1).text = "主键"
    d.save(buf)
    return buf.getvalue()


class TestValidationAndSniffing:
    def test_empty_content_raises(self) -> None:
        with pytest.raises(InvalidDocumentError):
            parse_document(b"", filename="empty.txt")

    def test_oversized_raises(self) -> None:
        with pytest.raises(DocumentTooLargeError):
            parse_document(
                b"1234567890",
                filename="big.txt",
                config=ParserConfig(max_file_bytes=5),
            )

    def test_unsupported_ext_raises(self) -> None:
        with pytest.raises(UnsupportedFormatError):
            parse_document(b"MZ...", filename="malware.exe")

    def test_fake_pdf_magic_raises(self) -> None:
        with pytest.raises(InvalidDocumentError, match=r"\.pdf"):
            parse_document(b"NOT_A_PDF_HEADER", filename="fake.pdf")

    def test_fake_png_magic_raises(self) -> None:
        with pytest.raises(InvalidDocumentError, match=r"\.png"):
            parse_document(b"NOT_A_PNG_HEADER", filename="fake.png")

    def test_path_traversal_filename_rejected(self) -> None:
        with pytest.raises(InvalidDocumentError, match="无效的文件名"):
            parse_document(b"hello world", filename="../../etc/notes.txt")


class TestLocalFormats:
    def test_text_and_markdown_and_html(self) -> None:
        txt = parse_document("第一行\n\n第二行".encode(), filename="readme.txt")
        assert isinstance(txt, ParsedDocument)
        assert "第一行" in txt.markdown
        assert len(txt.sources) >= 1
        for sp in txt.sources:
            assert txt.markdown[sp.start : sp.end]

        md = parse_document("# 标题\n\n内容".encode(), filename="doc.md")
        assert md.markdown.startswith("# 标题")

        html = parse_document(
            "<html><body><h1>标题</h1><p>正文内容</p><script>alert(1)</script></body></html>".encode(),
            filename="page.html",
        )
        assert "标题" in html.markdown
        assert "正文内容" in html.markdown
        assert "alert(1)" not in html.markdown

    def test_docx_local(self) -> None:
        doc = parse_document(_make_docx_bytes(), filename="sample.docx")
        assert "# 第一章 概述" in doc.markdown
        assert "这是 DOCX 正文段落。" in doc.markdown
        assert "| 字段 | 说明 |" in doc.markdown

    def test_image_local(self) -> None:
        png = _make_png_bytes()
        doc = parse_document(png, filename="diagram.png")
        assert len(doc.images) == 1
        assert doc.images[0].mime_type == "image/png"
        assert doc.images[0].original_ref in doc.markdown

    def test_pdf_local_blocks_images_and_spans(self) -> None:
        doc = parse_document(
            _make_pdf_bytes(),
            filename="arch.pdf",
            config=ParserConfig(engine="local"),
        )
        assert "## 1.1 系统架构" in doc.markdown
        assert "def hello_world():" in doc.markdown
        assert any(b.block_type == "code" for b in doc.blocks)
        assert len(doc.images) == 1
        assert len(doc.sources) >= 2
        for sp in doc.sources:
            assert 0 <= sp.start < sp.end <= len(doc.markdown)
            assert doc.markdown[sp.start : sp.end].strip()

    def test_parse_file_roundtrip(self, tmp_path: Path) -> None:
        p = tmp_path / "sample.md"
        p.write_text("# 标题\n\n段落", encoding="utf-8")
        doc = parse_file(p)
        assert "# 标题" in doc.markdown


class TestRemoteStreamAndFallback:
    def test_decode_stream_errors(self) -> None:
        with pytest.raises(RemoteParserError, match="缺少 metadata"):
            decode_read_stream([])

        with pytest.raises(RemoteParserError, match="缺少 metadata"):
            decode_read_stream([_FakeFrame("image", _FakeImage(original_ref="x", bytes=b"1"))])

        with pytest.raises(RemoteParserError, match="重复的 metadata"):
            decode_read_stream(
                [
                    _FakeFrame("meta", _FakeMeta(markdown_content="a")),
                    _FakeFrame("meta", _FakeMeta(markdown_content="b")),
                ]
            )

        with pytest.raises(RemoteParserError, match="服务端返回解析错误"):
            decode_read_stream([_FakeFrame("meta", _FakeMeta(error="boom"))])

        bad_span = SimpleNamespace(
            start=10,
            end=5,
            locator_json='{"type": "text"}',
        )
        with pytest.raises(RemoteParserError, match="超出 markdown 字符范围"):
            decode_read_stream(
                [_FakeFrame("meta", _FakeMeta(markdown_content="hello", source_blocks=[bad_span]))]
            )

    def test_remote_fallback_switch(self) -> None:
        data = b"hello fallback"
        cfg_no_fallback = ParserConfig(
            engine="builtin",
            docreader_address="127.0.0.1:59999",
            docreader_proto_dir="backend/proto/docreader",
            docreader_timeout=0.5,
            allow_local_fallback=False,
        )
        with pytest.raises(RemoteParserError):
            parse_document(data, filename="a.txt", config=cfg_no_fallback)

        cfg_fallback = ParserConfig(
            engine="builtin",
            docreader_address="127.0.0.1:59999",
            docreader_proto_dir="backend/proto/docreader",
            docreader_timeout=0.5,
            allow_local_fallback=True,
        )
        doc = parse_document(data, filename="a.txt", config=cfg_fallback)
        assert doc.markdown == "hello fallback"


class TestZeroCouplingAndIntegration:
    def test_docparser_has_no_forbidden_imports(self) -> None:
        forbidden_prefixes = (
            "backend.db",
            "backend.app",
            "fastapi",
            "celery",
            "pymilvus",
            "langchain",
        )
        root = Path(__file__).resolve().parents[1] / "backend" / "docparser"
        for py_file in root.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith(forbidden_prefixes), (
                            f"{py_file} 禁止导入 {alias.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith(forbidden_prefixes), (
                        f"{py_file} 禁止导入 {node.module}"
                    )

    def test_build_parser_config_adapter(self) -> None:
        settings = make_test_settings()
        cfg = build_parser_config(settings)
        assert cfg.engine == "auto"
        assert cfg.max_file_bytes == settings.kb_max_upload_bytes

    def test_upload_api_maps_docparser_errors(
        self, client: TestClient, user_factory, db_session: Session
    ) -> None:
        from backend.db.models import Role, Tenant

        tenant = Tenant(id="t-docparser", name="DocParser Tenant")
        db_session.add(tenant)
        db_session.flush()
        _, headers = user_factory("uploader_dp", role=Role.uploader, tenant_id=tenant.id)

        kb_resp = client.post(
            "/api/knowledge-bases",
            json={"name": "dp-kb", "description": "test"},
            headers=headers,
        )
        assert kb_resp.status_code == 201
        kb_id = kb_resp.json()["id"]

        bad_ext = client.post(
            f"/api/knowledge-bases/{kb_id}/sources/upload",
            files={"file": ("malware.exe", b"MZ123", "application/octet-stream")},
            headers=headers,
        )
        assert bad_ext.status_code == 400

        fake_pdf = client.post(
            f"/api/knowledge-bases/{kb_id}/sources/upload",
            files={"file": ("fake.pdf", b"NOT_A_PDF", "application/pdf")},
            headers=headers,
        )
        assert fake_pdf.status_code == 400

    def test_ingest_kb_document_and_dedup(self, db_session: Session, tmp_path: Path) -> None:
        kb = KnowledgeBase(name="docparser-kb", created_by="user-1")
        db_session.add(kb)
        db_session.flush()

        settings = make_test_settings()
        content = "# Section 1\n\n这是用于测试文档入库链路的正文内容。\n".encode()

        first = ingest_kb_document(
            db_session,
            knowledge_base_id=kb.id,
            filename="guide.md",
            content=content,
            settings=settings,
            asset_root=tmp_path,
        )
        assert first.status == "chunked"
        assert first.parent_count >= 1
        assert first.child_count >= 1

        dup = ingest_kb_document(
            db_session,
            knowledge_base_id=kb.id,
            filename="guide.md",
            content=content,
            settings=settings,
            asset_root=tmp_path,
        )
        assert dup.source_id == first.source_id
        assert dup.parent_count == first.parent_count
        assert dup.child_count == first.child_count

        reparsed = ingest_kb_document(
            db_session,
            knowledge_base_id=kb.id,
            filename="guide_v2.md",
            content=content,
            settings=settings,
            asset_root=tmp_path,
            force_reparse=True,
        )
        assert reparsed.source_id == first.source_id
        src = db_session.get(KnowledgeSource, first.source_id)
        assert src is not None
        assert src.filename == "guide_v2.md"
        chunks = list(
            db_session.scalars(select(KnowledgeChunk).where(KnowledgeChunk.source_id == src.id))
        )
        assert len(chunks) == reparsed.parent_count + reparsed.child_count

    def test_upload_limits_single_source_of_truth(
        self, client: TestClient, user_factory, db_session: Session
    ) -> None:
        from backend.app.config import UPLOAD_ENVELOPE_SLACK_BYTES, Settings
        from backend.db.models import Role, Tenant

        base = {
            "deepseek_api_key": "test-key",
            "database_url": "sqlite:///:memory:",
            "jwt_secret_key": "test-secret-key-at-least-32-chars-long",
        }
        s_default = Settings(_env_file=None, **base)
        assert s_default.max_file_size_mb == 50
        assert s_default.max_upload_size == 50
        assert s_default.kb_max_upload_bytes == 50 * 1024 * 1024

        s_weknora = Settings(_env_file=None, max_file_size_mb=80, **base)
        assert s_weknora.max_upload_size == 80
        assert s_weknora.kb_max_upload_bytes == 80 * 1024 * 1024

        s_legacy = Settings(_env_file=None, max_upload_size=32, **base)
        assert s_legacy.max_file_size_mb == 32
        assert s_legacy.kb_max_upload_bytes == 32 * 1024 * 1024

        s_bytes = Settings(_env_file=None, kb_max_upload_bytes=128, **base)
        assert s_bytes.max_file_size_mb == 1
        assert s_bytes.max_upload_size == 1
        assert s_bytes.kb_max_upload_bytes == 128

        tenant = Tenant(id="t-upload-limits", name="Upload Limits Tenant")
        db_session.add(tenant)
        db_session.flush()
        _, headers = user_factory("uploader_lim", role=Role.uploader, tenant_id=tenant.id)

        resp = client.get("/api/knowledge-bases/upload-limits", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["max_upload_size_bytes"] > 0
        assert body["max_upload_size_mb"] >= 1
        assert body["envelope_slack_bytes"] == UPLOAD_ENVELOPE_SLACK_BYTES

        kb_resp = client.post(
            "/api/knowledge-bases",
            json={"name": "lim-kb", "description": "test"},
            headers=headers,
        )
        assert kb_resp.status_code == 201
        kb_id = kb_resp.json()["id"]

        from backend.app.api.knowledge_bases import get_settings

        app = cast(FastAPI, client.app)
        tiny_settings = make_test_settings(kb_max_upload_bytes=10)
        orig = app.dependency_overrides.get(get_settings)
        app.dependency_overrides[get_settings] = lambda: tiny_settings
        try:
            too_big = client.post(
                f"/api/knowledge-bases/{kb_id}/sources/upload",
                files={"file": ("big.txt", b"x" * 11, "text/plain")},
                headers=headers,
            )
            assert too_big.status_code == 413
            assert "1 MiB" in too_big.json()["message"]
        finally:
            if orig is None:
                app.dependency_overrides.pop(get_settings, None)
            else:
                app.dependency_overrides[get_settings] = orig
