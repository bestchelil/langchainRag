"""process_document 流水线单测：内存 SQLite + 临时文件，不联网、不连 MySQL、不装 Milvus。"""

import shutil
import unittest
from pathlib import Path

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.services.processor import ProcessError, process_document_by_id
from backend.db.base import Base
from backend.db.models import DocumentChunk, DocumentStatus, PolicyDocument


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

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self):
        with self.factory() as session:
            session.execute(delete(DocumentChunk))
            session.execute(delete(PolicyDocument))
            session.commit()

    def _make_doc(self, session, content: str) -> PolicyDocument:
        path = self._tmpdir / f"doc-{len(content)}.txt"
        path.write_text(content, encoding="utf-8")
        doc = PolicyDocument(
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

    def test_process_writes_chunks_and_keeps_pending(self):
        with self.factory() as session:
            doc = self._make_doc(session, "第一条政策内容。\n" * 40)
            result = process_document_by_id(session, doc.id)
            self.assertGreater(result.chunk_count, 0)
            chunks = list(
                session.scalars(
                    select(DocumentChunk)
                    .where(DocumentChunk.document_id == doc.id)
                    .order_by(DocumentChunk.seq)
                ).all()
            )
            self.assertEqual(len(chunks), result.chunk_count)
            # 关键断言：切分不置 ready（ready 由向量化阶段置位）
            self.assertEqual(result.status, DocumentStatus.pending)

    def test_process_empty_text_marks_failed(self):
        with self.factory() as session:
            doc = self._make_doc(session, "   ")
            with self.assertRaises(ProcessError):
                process_document_by_id(session, doc.id)
            failed = session.get(PolicyDocument, doc.id)
            assert failed is not None
            self.assertEqual(failed.status, DocumentStatus.failed)
            self.assertIsNotNone(failed.error_message)


if __name__ == "__main__":
    unittest.main()
