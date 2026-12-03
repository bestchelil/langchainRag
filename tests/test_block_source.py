"""版面块抽取 + 版面感知切分 + 来源字段传递 单测（docs/12 A 档基础闭环）。

覆盖：extract_blocks（text/image 块 + page/bbox/block_type + flags）、
chunk_blocks（text 复用递归切分、image/table 整块保留、子块 seq 连续）、
process_document 来源字段持久化（PDF 版面路径 vs 纯文本兜底）、
检索来源回填（_backfill_child_source）与来源头页码。
"""

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.services import processor
from backend.app.services.chunker import chunk_blocks, serialize_bbox
from backend.app.services.extractor import Block, _map_block_type, extract_blocks
from backend.app.services.processor import process_document_by_id
from backend.app.services.retrieval_service import (
    ParentBlock,
    _backfill_child_source,
    _context_header,
)
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument


def _write_pdf(path: Path, text: str, *, with_image: bool = True) -> Path:
    """写一个最小 PDF：一行文本 + 一个图片块（图片块用于验证 block_type=image）。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)  # 内置 Helvetica 不支持 CJK，故测试 PDF 用 ASCII
    if with_image:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10))
        pix.clear_with(255)
        page.insert_image(pymupdf.Rect(300, 300, 340, 340), pixmap=pix)
    doc.save(str(path))
    doc.close()
    return path


class BlockSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = Path(__file__).resolve().parent / ".tmp_blocks"
        cls._tmpdir.mkdir(parents=True, exist_ok=True)
        cls._pdf = _write_pdf(cls._tmpdir / "probe.pdf", "First paragraph. Second paragraph.")
        cls._txt = cls._tmpdir / "probe.txt"
        cls._txt.write_text("纯文本兜底路径。", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def _make_engine(self):
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(engine)
        return engine

    # ------------------------------------------------------------------
    # 抽取层
    # ------------------------------------------------------------------
    def test_map_block_type(self):
        self.assertEqual(_map_block_type(0), "text")
        self.assertEqual(_map_block_type(1), "image")
        self.assertEqual(_map_block_type(99), "text")  # 未知值按 text 兜底

    def test_extract_blocks_returns_text_and_image_blocks(self):
        blocks = extract_blocks(self._pdf, "pdf")
        types = {b.block_type for b in blocks}
        self.assertIn("text", types)
        self.assertIn("image", types)
        for b in blocks:
            self.assertIsInstance(b.page, int)
            self.assertGreaterEqual(b.page, 1)
            self.assertIsNotNone(b.bbox)
            self.assertEqual(len(b.bbox), 4)
        image_blocks = [b for b in blocks if b.block_type == "image"]
        self.assertTrue(image_blocks)
        # 图片块的占位串不当作内容
        self.assertTrue(all(b.text == "" for b in image_blocks))
        text_blocks = [b for b in blocks if b.block_type == "text"]
        self.assertTrue(any(b.text for b in text_blocks))

    def test_extract_blocks_non_pdf_returns_empty(self):
        self.assertEqual(extract_blocks(self._txt, "txt"), [])

    # ------------------------------------------------------------------
    # 切分层
    # ------------------------------------------------------------------
    def test_chunk_blocks_text_reuses_recursive_and_keeps_source(self):
        blocks = [
            Block(page=1, bbox=(1.0, 2.0, 3.0, 4.0), block_type="text", text="第一句。" * 500)
        ]
        parents = chunk_blocks(blocks)
        self.assertGreater(len(parents), 1)  # 长文本拆出多个父块
        for p in parents:
            self.assertEqual(p.block_type, "text")
            self.assertEqual(p.page, 1)
            self.assertEqual(p.bbox, (1.0, 2.0, 3.0, 4.0))
            self.assertTrue(p.children)
            self.assertTrue(all(c.block_type == "text" and c.page == 1 for c in p.children))
        seqs = [c.seq for p in parents for c in p.children]
        self.assertEqual(seqs, list(range(len(seqs))))  # 子块 seq 全文档连续

    def test_chunk_blocks_image_no_children(self):
        blocks = [Block(page=2, bbox=(0.0, 0.0, 10.0, 10.0), block_type="image", text="")]
        parents = chunk_blocks(blocks)
        self.assertEqual(len(parents), 1)
        self.assertEqual(parents[0].content, "")
        self.assertEqual(parents[0].children, ())
        self.assertEqual(parents[0].page, 2)
        self.assertEqual(parents[0].block_type, "image")

    def test_chunk_blocks_table_kept_whole(self):
        blocks = [Block(page=3, bbox=None, block_type="table", text="| 表头 | 值 |")]
        parents = chunk_blocks(blocks)
        self.assertEqual(len(parents), 1)
        self.assertEqual(len(parents[0].children), 1)
        self.assertEqual(parents[0].children[0].content, "| 表头 | 值 |")
        self.assertEqual(parents[0].block_type, "table")

    def test_chunk_blocks_skips_blank_text(self):
        blocks = [Block(page=1, bbox=None, block_type="text", text="   \n  ")]
        self.assertEqual(chunk_blocks(blocks), [])

    def test_serialize_bbox(self):
        self.assertEqual(serialize_bbox((1.234, 2.0, 3.5, 4.999)), "1.23,2.00,3.50,5.00")
        self.assertIsNone(serialize_bbox(None))

    # ------------------------------------------------------------------
    # 来源持久化（process_document）
    # ------------------------------------------------------------------
    def _make_pdf_doc(self, session, path: Path, filename: str) -> TechnicalDocument:
        doc = TechnicalDocument(
            filename=filename,
            stored_path=str(path),
            content_type="application/pdf",
            status=DocumentStatus.pending,
            chunk_count=0,
            index_version=1,
            content_hash=f"hash-{filename}",
        )
        session.add(doc)
        session.commit()
        return doc

    def test_process_pdf_persists_source_fields(self):
        settings = Settings(
            deepseek_api_key="test-key", database_url="sqlite://", jwt_secret_key="test-secret"
        )
        engine = self._make_engine()
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with patch.object(processor, "get_settings", return_value=settings):
            with factory() as session:
                doc = self._make_pdf_doc(session, self._pdf, "probe.pdf")
                result = process_document_by_id(session, doc.id)
                self.assertGreater(result.chunk_count, 0)
                children = list(
                    session.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.document_id == doc.id,
                            DocumentChunk.chunk_role == ChunkRole.child,
                        )
                    ).all()
                )
                self.assertTrue(any(c.block_type == "text" for c in children))
                self.assertTrue(any(c.page is not None for c in children))
                self.assertTrue(any(c.bbox is not None for c in children))
                # 图片块产生空父块行（记录来源，无子块）
                image_parents = list(
                    session.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.document_id == doc.id,
                            DocumentChunk.chunk_role == ChunkRole.parent,
                            DocumentChunk.block_type == "image",
                        )
                    ).all()
                )
                self.assertTrue(image_parents)
                self.assertTrue(all(p.content == "" and p.page is not None for p in image_parents))

    def test_process_txt_falls_back_source_empty(self):
        settings = Settings(
            deepseek_api_key="test-key", database_url="sqlite://", jwt_secret_key="test-secret"
        )
        engine = self._make_engine()
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with patch.object(processor, "get_settings", return_value=settings):
            with factory() as session:
                doc = TechnicalDocument(
                    filename="probe.txt",
                    stored_path=str(self._txt),
                    content_type="text/plain",
                    status=DocumentStatus.pending,
                    chunk_count=0,
                    index_version=1,
                    content_hash="hash-probe.txt",
                )
                session.add(doc)
                session.commit()
                result = process_document_by_id(session, doc.id)
                self.assertGreater(result.chunk_count, 0)
                rows = list(
                    session.scalars(
                        select(DocumentChunk).where(DocumentChunk.document_id == doc.id)
                    ).all()
                )
                # 纯文本路径：来源字段为空（不伪造 page/bbox）
                self.assertTrue(
                    all(r.block_type is None and r.page is None and r.bbox is None for r in rows)
                )

    # ------------------------------------------------------------------
    # 检索来源回填 + 来源头
    # ------------------------------------------------------------------
    def test_backfill_child_source(self):
        engine = self._make_engine()
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with factory() as session:
            doc = TechnicalDocument(
                filename="p.pdf",
                stored_path="x",
                content_type="application/pdf",
                status=DocumentStatus.pending,
                chunk_count=0,
                index_version=1,
                content_hash="hash-backfill",
            )
            session.add(doc)
            session.commit()
            doc.status = DocumentStatus.ready
            session.add(
                DocumentChunk(
                    id="parent-source",
                    document_id=doc.id,
                    seq=0,
                    content="parent",
                    chunk_role=ChunkRole.parent,
                )
            )
            session.add(
                DocumentChunk(
                    id="child-source",
                    document_id=doc.id,
                    seq=0,
                    content="c",
                    token_count=1,
                    chunk_role=ChunkRole.child,
                    parent_id="parent-source",
                    block_type="text",
                    page=5,
                    bbox="1.00,2.00,3.00,4.00",
                )
            )
            session.commit()
            children = [
                {
                    "id": "child-source",
                    "document_id": doc.id,
                    "seq": 0,
                    "parent_id": "parent-source",
                    "parent_seq": 0,
                    "content": "c",
                }
            ]
            _backfill_child_source(session, children)
            self.assertEqual(children[0]["block_type"], "text")
            self.assertEqual(children[0]["page"], 5)
            self.assertEqual(children[0]["bbox"], "1.00,2.00,3.00,4.00")
            self.assertIsNone(children[0]["anchor_id"])

    def test_context_header_includes_page(self):
        block = ParentBlock(
            parent_id="p",
            document_id="d",
            parent_seq=2,
            content="x",
            truncated=False,
            filename="手册.pdf",
            page=7,
        )
        self.assertEqual(_context_header(block), "【手册.pdf · 父块#3 · 第7页】")
        block.page = None
        self.assertEqual(_context_header(block), "【手册.pdf · 父块#3】")


if __name__ == "__main__":
    unittest.main()
