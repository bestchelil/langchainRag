"""Purge API and maintenance scripts without external MySQL/Milvus."""

import io
import shutil
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import factory
from backend.app.config import Settings
from backend.app.factory import create_app
from backend.app.security import get_current_user
from backend.app.services import documents_service, vector_store
from backend.db.base import Base
from backend.db.models import AuditLog, DocumentChunk, TechnicalDocument, Role, User
from backend.db.session import get_db
from backend.scripts import purge_deleted, reconcile_milvus


class PurgeDeletedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parent / ".tmp" / "purge-deleted"
        cls.root.mkdir(parents=True, exist_ok=True)
        cls.engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(cls.engine)
        cls.sessions = sessionmaker(bind=cls.engine, expire_on_commit=False)
        cls.settings = Settings(
            deepseek_api_key="test",
            database_url="sqlite://",
            jwt_secret_key="secret",
            upload_path=cls.root,
        )
        cls.app = create_app()
        cls.admin = User(
            id="admin-purge", username="admin-purge", hashed_password="unused", role=Role.admin
        )
        cls.app.dependency_overrides[get_current_user] = lambda: cls.admin
        cls.app.dependency_overrides[get_db] = lambda: cls.sessions()
        cls.client = TestClient(cls.app, raise_server_exceptions=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)
        cls.engine.dispose()

    def setUp(self):
        class FakeMilvus:
            def has_collection(self, collection):
                return True

        self.fake_milvus = FakeMilvus()
        self.patches = [
            patch.object(factory, "get_settings", return_value=self.settings),
            patch("backend.app.services.purge_service.get_settings", return_value=self.settings),
            patch.object(documents_service, "get_settings", return_value=self.settings),
            patch("backend.scripts.reconcile_milvus.get_settings", return_value=self.settings),
            patch.object(vector_store, "get_milvus_client", return_value=self.fake_milvus),
            patch.object(vector_store, "delete_document_vectors"),
            patch.object(purge_deleted, "get_session_factory", return_value=self.sessions),
            patch.object(reconcile_milvus, "get_session_factory", return_value=self.sessions),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        from backend.app.rate_limit import limiter

        limiter.reset()
        with self.sessions() as session:
            session.query(DocumentChunk).delete()
            session.query(TechnicalDocument).delete()
            session.query(AuditLog).delete()
            session.commit()

    def create_document(self, name: str, *, deleted: bool, age_days: int = 0):
        file = self.root / name
        file.write_text(name, encoding="utf-8")
        with self.sessions() as session:
            doc = TechnicalDocument(
                filename=name,
                stored_path=str(file),
                content_type="text/plain",
                content_hash=name,
                deleted_at=datetime.now(UTC) - timedelta(days=age_days) if deleted else None,
            )
            session.add(doc)
            session.flush()
            document_id = doc.id
            session.add(DocumentChunk(document_id=document_id, seq=0, content="chunk"))
            session.commit()
        return document_id, file

    def test_manual_purges_fresh_and_old_but_not_live_and_audits(self):
        fresh, fresh_file = self.create_document("fresh.txt", deleted=True)
        old, old_file = self.create_document("old.txt", deleted=True, age_days=8)
        live, live_file = self.create_document("live.txt", deleted=False)
        response = self.client.post("/api/documents/purge-deleted")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["deleted_count"], 2)
        with self.sessions() as session:
            self.assertIsNone(session.get(TechnicalDocument, fresh))
            self.assertIsNone(session.get(TechnicalDocument, old))
            self.assertIsNotNone(session.get(TechnicalDocument, live))
            fresh_audit = session.scalar(select(AuditLog).where(AuditLog.resource_id == fresh))
            old_audit = session.scalar(select(AuditLog).where(AuditLog.resource_id == old))
            assert fresh_audit is not None
            assert old_audit is not None
            self.assertEqual(fresh_audit.username, self.admin.username)
            self.assertEqual(old_audit.action, "purge_deleted")
            self.assertEqual(
                session.query(DocumentChunk).filter(DocumentChunk.document_id == live).count(), 1
            )
        self.assertFalse(fresh_file.exists())
        self.assertFalse(old_file.exists())
        self.assertTrue(live_file.exists())
        self.assertEqual(
            self.client.post("/api/documents/purge-deleted").json()["data"]["deleted_count"], 0
        )

    def test_auth_rejects_non_admin_and_missing_token(self):
        target, file = self.create_document("auth.txt", deleted=True)
        self.app.dependency_overrides[get_current_user] = lambda: User(
            id="viewer", username="viewer", hashed_password="unused", role=Role.viewer
        )
        self.addCleanup(
            self.app.dependency_overrides.__setitem__, get_current_user, lambda: self.admin
        )
        self.assertEqual(self.client.post("/api/documents/purge-deleted").status_code, 403)
        self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual(self.client.post("/api/documents/purge-deleted").status_code, 401)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(TechnicalDocument, target))
        self.assertTrue(file.exists())

    def test_milvus_failure_keeps_tombstones_and_files(self):
        target, file = self.create_document("milvus.txt", deleted=True)
        with patch.object(
            vector_store, "delete_document_vectors", side_effect=RuntimeError("milvus down")
        ):
            response = self.client.post("/api/documents/purge-deleted")
        self.assertEqual(response.status_code, 502, response.text)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(TechnicalDocument, target))
            self.assertEqual(
                session.query(DocumentChunk).filter(DocumentChunk.document_id == target).count(), 1
            )
        self.assertTrue(file.exists())

    def test_partial_failure_commits_prior_document_and_retries_remaining(self):
        first, _ = self.create_document("partial-old.txt", deleted=True, age_days=2)
        second, second_file = self.create_document("partial-new.txt", deleted=True, age_days=1)
        calls = []

        def sometimes_fail(client, collection, document_id):
            calls.append(document_id)
            if document_id == second:
                raise RuntimeError("Milvus intermittent failure")

        with patch.object(vector_store, "delete_document_vectors", side_effect=sometimes_fail):
            response = self.client.post("/api/documents/purge-deleted")
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(calls, [first, second])
        with self.sessions() as session:
            self.assertIsNone(session.get(TechnicalDocument, first))
            self.assertIsNotNone(session.get(TechnicalDocument, second))
        self.assertTrue(second_file.exists())
        retry_response = self.client.post("/api/documents/purge-deleted")
        self.assertEqual(retry_response.json()["data"]["deleted_count"], 1)

    def test_absent_milvus_collection_is_empty_safe_noop(self):
        target, _ = self.create_document("absent-collection.txt", deleted=True)
        with patch.object(self.fake_milvus, "has_collection", return_value=False):
            response = self.client.post("/api/documents/purge-deleted")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["deleted_count"], 1)
        with self.sessions() as session:
            self.assertIsNone(session.get(TechnicalDocument, target))

    def test_script_retains_seven_days_and_dry_run_does_not_delete(self):
        fresh, _ = self.create_document("script-fresh.txt", deleted=True)
        old, _ = self.create_document("script-old.txt", deleted=True, age_days=8)
        self.assertEqual(purge_deleted.RETAIN_DAYS, 7)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(purge_deleted.purge_deleted_documents(), 0)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(TechnicalDocument, old))
        self.assertEqual(purge_deleted.purge_deleted_documents(apply=True), 1)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(TechnicalDocument, fresh))
            self.assertIsNone(session.get(TechnicalDocument, old))

    def test_reconcile_reports_all_rows_and_only_deletes_orphans_or_tombstones(self):
        live, _ = self.create_document("reconcile-live.txt", deleted=False)
        dead, _ = self.create_document("reconcile-dead.txt", deleted=True)

        class FakeMilvus:
            def __init__(self):
                self.deleted = []

            def query(self, **kwargs):
                return [{"document_id": live}, {"document_id": dead}, {"document_id": "orphan"}]

            def delete(self, **kwargs):
                self.deleted.append(kwargs["filter"])

        fake = FakeMilvus()
        with (
            patch.object(reconcile_milvus, "get_milvus_client", return_value=fake),
            patch("sys.argv", ["reconcile_milvus", "--apply"]),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                reconcile_milvus.main()
        self.assertIn(dead, output.getvalue())
        self.assertIn("orphan", output.getvalue())
        self.assertNotIn(live, output.getvalue())
        self.assertEqual(len(fake.deleted), 2)
