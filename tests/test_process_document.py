"""process_document 流水线单测：内存 SQLite + 临时文件，不联网、不连 MySQL、不装 Milvus。"""

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config import Settings
from backend.app.services import processor
from backend.app.services.processor import ProcessError, process_document_by_id
from backend.db.base import Base
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument


class ProcessDocumentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = Path(__file__).resolve().parent / ".tmp_process"
        cls._tmpdir.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(engine)
        cls.factory = sessionmaker(bind=engine, expire_on_commit=False)
        # 两级切分的 chunk 尺寸来自 Settings；用默认值即可，无需读 backend/.env
        cls.settings = Settings(
            deepseek_api_key="test-key",
            database_url="sqlite://",
            jwt_secret_key="test-secret",
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self):
        with self.factory() as session:
            session.execute(delete(DocumentChunk))
            session.execute(delete(TechnicalDocument))
            session.commit()

    def _make_doc(self, session, content: str) -> TechnicalDocument:
        path = self._tmpdir / f"doc-{len(content)}.txt"
        path.write_text(content, encoding="utf-8")
        doc = TechnicalDocument(
            filename=path.name,
            stored_path=str(path),
            content_type="text/plain",
            status=DocumentStatus.pending,
            chunk_count=0,
            index_version=1,
            content_hash=f"hash-{len(content)}",
        )
        session.add(doc)
        session.commit()
        return doc

    def test_process_writes_parent_and_child_rows(self):
        with patch.object(processor, "get_settings", return_value=self.settings):
            with self.factory() as session:
                doc = self._make_doc(session, "第一条政策内容。\n" * 40)
                result = process_document_by_id(session, doc.id)
                self.assertGreater(result.chunk_count, 0)
                parents = list(
                    session.scalars(
                        select(DocumentChunk)
                        .where(
                            DocumentChunk.document_id == doc.id,
                            DocumentChunk.chunk_role == ChunkRole.parent,
                        )
                        .order_by(DocumentChunk.seq)
                    ).all()
                )
                children = list(
                    session.scalars(
                        select(DocumentChunk)
                        .where(
                            DocumentChunk.document_id == doc.id,
                            DocumentChunk.chunk_role == ChunkRole.child,
                        )
                        .order_by(DocumentChunk.seq)
                    ).all()
                )
                self.assertGreater(len(parents), 0)
                # chunk_count 语义 = 子块数（= Milvus 行数），不含父块
                self.assertEqual(len(children), result.chunk_count)
                parent_ids = {p.id for p in parents}
                for c in children:
                    self.assertIn(c.parent_id, parent_ids)  # 每个子块都挂在父块下
                # 关键断言：切分不置 ready（ready 由向量化阶段置位）
                self.assertEqual(result.status, DocumentStatus.pending)

    def test_process_empty_text_marks_failed(self):
        with patch.object(processor, "get_settings", return_value=self.settings):
            with self.factory() as session:
                doc = self._make_doc(session, "   ")
                with self.assertRaises(ProcessError):
                    process_document_by_id(session, doc.id)
                failed = session.get(TechnicalDocument, doc.id)
                assert failed is not None
                self.assertEqual(failed.status, DocumentStatus.failed)
                self.assertIsNotNone(failed.error_message)


if __name__ == "__main__":
    unittest.main()
