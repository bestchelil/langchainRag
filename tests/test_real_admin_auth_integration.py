"""Exercise real bearer JWT authentication against an isolated SQLite database."""

import hashlib
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app import security
from backend.app.api import auth, knowledge_bases, wiki_pages
from backend.app.config import get_settings
from backend.app.services import knowledge_ingest
from backend.app.services.weknora_reader import ParsedDocument
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.models import Role, User
from backend.db.session import get_db
from backend.db.wiki_models import WikiPage, WikiRevision


@pytest.fixture
def setup(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    for model in (User, KnowledgeBase, KnowledgeSource, KnowledgeChunk, WikiPage, WikiRevision):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add_all([
            User(id='admin', username='admin', hashed_password='unused', role=Role.admin, disabled=False),
            User(id='viewer', username='viewer', hashed_password='unused', role=Role.viewer, disabled=False),
            User(id='uploader', username='uploader', hashed_password='unused', role=Role.uploader, disabled=False),
            KnowledgeBase(id='kb', name='test', created_by='admin'),
            KnowledgeSource(id='source', knowledge_base_id='kb', filename='test.txt', source_sha256='hash', artifact_path='unused'),
            KnowledgeChunk(id='chunk', source_id='source', sequence=0, start_offset=0, end_offset=4, content='text', locators=[]),
            WikiPage(id='page', knowledge_base_id='kb', slug='concept/a', title='A', page_type='concept', content='old', version=1, evidence_refs=[{'chunk_id': 'chunk', 'document_id': 'source'}]),
        ])
        session.commit()
    settings = SimpleNamespace(jwt_secret_key='offline-' * 6, jwt_algorithm='HS256', jwt_expire_minutes=30,
        isolated_pdf_import_enabled=True, isolated_pdf_proto_dir='trusted', isolated_pdf_grpc_address='localhost:50051', isolated_pdf_grpc_token='', isolated_pdf_grpc_tls=False, isolated_pdf_grpc_timeout=2, isolated_pdf_max_bytes=1024)
    monkeypatch.setattr(security, 'get_settings', lambda: settings)
    monkeypatch.setattr(knowledge_bases, 'get_session_factory', lambda: lambda: Session(engine))
    monkeypatch.setattr(wiki_pages, 'get_session_factory', lambda: lambda: Session(engine))
    monkeypatch.setattr(knowledge_ingest.weknora_grpc, 'load_protocol', lambda path: None)
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(knowledge_bases.router)
    app.include_router(wiki_pages.router)
    def db():
        with Session(engine) as session:
            yield session
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as client:
        yield client, engine, settings
    engine.dispose()


def bearer(user_id='admin', role='admin'):
    return {'Authorization': 'Bearer ' + security.create_access_token(user_id, role)}


def upload(client, headers):
    return client.post('/knowledge-bases/kb/sources/pdf', headers=headers,
                       files={'file': ('file.pdf', b'%PDF-1.4 test', 'application/pdf')})


def pdf_counts(engine):
    with Session(engine) as session:
        return (len(session.scalars(select(KnowledgeSource).where(KnowledgeSource.filename == 'file.pdf')).all()),
                len(session.scalars(select(KnowledgeChunk).where(KnowledgeChunk.source_id != 'source')).all()))


@pytest.mark.parametrize('change,expected', [('demote', 403), ('disable', 401), ('delete', 401), ('replace', 401), ('none', 201)])
def test_pdf_rechecks_actual_user_after_parser(setup, monkeypatch, change, expected):
    client, engine, _ = setup
    calls = []
    def parse(address, content, **kwargs):
        calls.append(True)
        with Session(engine) as session:
            user = session.get(User, 'admin')
            if change == 'demote':
                user.role = Role.viewer
            elif change == 'disable':
                user.disabled = True
            elif change in ('delete', 'replace'):
                session.delete(user)
                session.flush()
                if change == 'replace':
                    session.add(User(id='replacement', username='admin', hashed_password='unused', role=Role.admin, disabled=False))
            session.commit()
        return ParsedDocument('parsed text', {}, (), (), hashlib.sha256(content).hexdigest())
    monkeypatch.setattr(knowledge_ingest.weknora_grpc, 'parse_bytes', parse)
    response = upload(client, bearer())
    assert response.status_code == expected
    assert calls == [True]
    assert pdf_counts(engine) == ((1, 1) if change == 'none' else (0, 0))


def test_pdf_rejects_invalid_and_nonadmin_before_parser(setup, monkeypatch):
    client, engine, settings = setup
    calls = []
    monkeypatch.setattr(knowledge_ingest.weknora_grpc, 'parse_bytes', lambda *a, **k: calls.append(True))
    expired = jwt.encode({'sub': 'admin', 'exp': datetime.now(UTC) - timedelta(seconds=1)}, settings.jwt_secret_key, algorithm='HS256')
    forged = jwt.encode({'sub': 'admin', 'exp': datetime.now(UTC) + timedelta(minutes=5)}, 'wrong-secret-with-at-least-32-bytes-long', algorithm='HS256')
    for headers, status in [({}, 401), ({'Authorization': 'Bearer ' + expired}, 401), ({'Authorization': 'Bearer ' + forged}, 401), (bearer('viewer', 'admin'), 403)]:
        assert upload(client, headers).status_code == status
    assert not calls
    assert pdf_counts(engine) == (0, 0)


def test_wiki_real_jwt_role_and_database_revocation(setup, monkeypatch):
    client, engine, _ = setup
    base = '/knowledge-bases/kb/wiki-pages'
    admin = bearer()
    viewer_claiming_admin = bearer('viewer', 'admin')
    model_calls = []
    monkeypatch.setattr(wiki_pages, 'create_model', lambda **kwargs: model_calls.append(True))
    payload = {'source_id': 'source', 'confirm_model_costs': True}
    edit = {'expected_version': 1, 'title': 'Edited', 'content': 'reviewed'}
    for headers, status in [({}, 401), (viewer_claiming_admin, 403), ({'Authorization': 'Bearer bad-token'}, 401)]:
        assert client.get(base, headers=headers).status_code == status
        assert client.get(base + '/page', headers=headers).status_code == status
        assert client.put(base + '/page', headers=headers, json=edit).status_code == status
        assert client.post(base + '/generate', headers=headers, json=payload).status_code == status
    assert not model_calls
    assert client.get(base, headers=admin).json()[0]['id'] == 'page'
    assert client.get(base + '/page', headers=admin).status_code == 200
    assert client.put(base + '/page', headers=admin, json=edit).json()['version'] == 2
    with Session(engine) as session:
        session.get(User, 'admin').role = Role.viewer
        session.commit()
    assert client.get(base, headers=admin).status_code == 403
    with Session(engine) as session:
        user = session.get(User, 'admin')
        user.role = Role.admin
        user.disabled = True
        session.commit()
    assert client.get(base, headers=admin).status_code == 401


def test_login_and_recreated_username_cannot_reuse_old_tokens(setup, monkeypatch):
    client, engine, settings = setup
    monkeypatch.setattr(auth, 'verify_password', lambda raw, hashed: True)
    monkeypatch.setattr(auth, 'record_audit', lambda *args, **kwargs: None)
    response = client.post('/auth/token', data={'username': 'admin', 'password': 'test'})
    assert response.status_code == 200
    token = response.json()['data']['access_token']
    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=['HS256'])
    assert payload['sub'] == 'admin' and payload['sub_type'] == 'user_id'
    headers = {'Authorization': 'Bearer ' + token}
    base = '/knowledge-bases/kb/wiki-pages'
    assert client.get(base, headers=headers).status_code == 200
    legacy = jwt.encode({'sub': 'admin', 'exp': datetime.now(UTC) + timedelta(minutes=5)},
                        settings.jwt_secret_key, algorithm='HS256')
    assert client.get(base, headers={'Authorization': 'Bearer ' + legacy}).status_code == 401
    with Session(engine) as session:
        session.delete(session.get(User, 'admin'))
        session.flush()
        session.add(User(id='new-id', username='admin', hashed_password='unused', role=Role.admin, disabled=False))
        session.commit()
    assert client.get(base, headers=headers).status_code == 401
    assert client.get(base, headers={'Authorization': 'Bearer ' + legacy}).status_code == 401
    response = client.post('/auth/token', data={'username': 'admin', 'password': 'test'})
    assert response.status_code == 200
    fresh = response.json()['data']['access_token']
    assert jwt.decode(fresh, settings.jwt_secret_key, algorithms=['HS256'])['sub'] == 'new-id'
    assert client.get(base, headers={'Authorization': 'Bearer ' + fresh}).status_code == 200


@pytest.mark.parametrize('change,expected', [('demote', 403), ('disable', 401), ('delete', 401), ('expired', 401)])
def test_wiki_generation_rechecks_revoked_admin_token(setup, monkeypatch, change, expected):
    client, engine, settings = setup
    calls = []
    monkeypatch.setattr(wiki_pages, 'create_model', lambda **kwargs: object())

    async def invoke(model, prompt):
        calls.append(prompt)
        if len(calls) == 1:
            if change == 'expired':
                time.sleep(1.1)
            else:
                with Session(engine) as session:
                    user = session.get(User, 'admin')
                    if change == 'demote':
                        user.role = Role.viewer
                    elif change == 'disable':
                        user.disabled = True
                    elif change == 'delete':
                        session.delete(user)
                    session.commit()
            return '[{"title":"Topic","page_type":"concept","chunk_ids":["chunk"]}]', None
        return 'draft text', None

    monkeypatch.setattr(wiki_pages, 'invoke_text', invoke)
    if change == 'expired':
        token = jwt.encode(
            {'sub': 'admin', 'sub_type': 'user_id', 'role': 'admin',
             'exp': datetime.now(UTC) + timedelta(seconds=1)},
            settings.jwt_secret_key, algorithm='HS256')
        headers = {'Authorization': 'Bearer ' + token}
    else:
        headers = bearer()
    response = client.post('/knowledge-bases/kb/wiki-pages/generate', headers=headers,
                           json={'source_id': 'source', 'confirm_model_costs': True})
    assert response.status_code == expected
    assert len(calls) == 1
    with Session(engine) as session:
        assert len(session.scalars(select(WikiPage)).all()) == 1


@pytest.mark.parametrize('case,expected', [('uploader', 403), ('expired', 401), ('disabled', 401), ('valid', 200)])
def test_wiki_generation_real_jwt_auth_matrix_before_model(setup, monkeypatch, case, expected):
    client, engine, settings = setup
    calls = []
    monkeypatch.setattr(wiki_pages, 'create_model', lambda **kwargs: calls.append('model') or object())

    async def invoke(model, prompt):
        calls.append(prompt)
        if len(calls) == 2:
            return '[{"title":"Topic","page_type":"concept","chunk_ids":["chunk"]}]', None
        return 'draft text', None

    monkeypatch.setattr(wiki_pages, 'invoke_text', invoke)
    if case == 'uploader':
        headers = bearer('uploader', 'uploader')
    elif case == 'expired':
        token = jwt.encode(
            {'sub': 'admin', 'sub_type': 'user_id', 'role': 'admin',
             'exp': datetime.now(UTC) - timedelta(seconds=1)},
            settings.jwt_secret_key, algorithm='HS256')
        headers = {'Authorization': 'Bearer ' + token}
    else:
        headers = bearer()
    if case == 'disabled':
        with Session(engine) as session:
            session.get(User, 'admin').disabled = True
            session.commit()
    response = client.post('/knowledge-bases/kb/wiki-pages/generate', headers=headers,
                           json={'source_id': 'source', 'confirm_model_costs': True})
    assert response.status_code == expected
    if expected != 200:
        assert calls == []
        return
    assert response.json()['status'] == 'needs_review'
    assert response.json()['drafts'][0]['evidence_refs'] == [{'chunk_id': 'chunk', 'document_id': 'source'}]
    assert len(calls) == 3
    with Session(engine) as session:
        assert len(session.scalars(select(WikiPage)).all()) == 2
