"""Administrator-only isolated knowledge-base metadata and source inspection.

Legacy document, chunk and search endpoints do not use these tables. The search
endpoint here is literal debugging only, not vector retrieval or RAG.
"""

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.config import get_settings
from backend.app.security import get_current_user, oauth2_scheme, require_kb_role, require_role
from backend.app.services.isolated_milvus import IsolatedMilvusBackend, IsolatedMilvusError
from backend.app.services.knowledge_embedding import (
    KnowledgeEmbeddingError,
    OpenAICompatibleEmbeddings,
)
from backend.app.services.knowledge_ingest import (
    ingest_text_upload,
    ingest_validated_snapshot,
    parse_pdf_upload,
)
from backend.app.services.knowledge_vector import KnowledgeVectorError, search_knowledge_base
from backend.app.services.weknora_reader import ParseResponseError
from backend.db.knowledge_models import (
    KbRole,
    KnowledgeBase,
    KnowledgeBaseMember,
    KnowledgeChunk,
    KnowledgeSource,
)
from backend.db.models import Role, User
from backend.db.session import get_db, get_session_factory

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


class CreateKnowledgeBase(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class UpsertMemberRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)
    role: KbRole = KbRole.viewer


@router.post("", status_code=201)
def create_knowledge_base(
    payload: CreateKnowledgeBase,
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader)),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="知识库名称不能为空")
    kb = KnowledgeBase(
        name=name,
        description=payload.description,
        created_by=user.id,
        tenant_id=user.tenant_id,
    )
    session.add(kb)
    session.flush()
    session.add(
        KnowledgeBaseMember(
            knowledge_base_id=kb.id,
            user_id=user.id,
            role=KbRole.owner,
        )
    )
    session.commit()
    session.refresh(kb)
    return {"id": kb.id, "name": kb.name}


@router.get("")
def list_knowledge_bases(
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin, Role.uploader, Role.viewer)),
):
    if user.role == Role.admin:
        stmt = select(KnowledgeBase)
        if user.tenant_id is not None:
            stmt = stmt.where(KnowledgeBase.tenant_id == user.tenant_id)
        rows = session.scalars(stmt.order_by(KnowledgeBase.created_at.desc())).all()
    else:
        stmt = (
            select(KnowledgeBase)
            .join(KnowledgeBaseMember, KnowledgeBaseMember.knowledge_base_id == KnowledgeBase.id)
            .where(KnowledgeBaseMember.user_id == user.id)
        )
        if user.tenant_id is not None:
            stmt = stmt.where(KnowledgeBase.tenant_id == user.tenant_id)
        rows = session.scalars(stmt.order_by(KnowledgeBase.created_at.desc())).all()
    return [{"id": row.id, "name": row.name} for row in rows]


@router.post("/{knowledge_base_id}/members", status_code=201)
def upsert_kb_member(
    knowledge_base_id: str,
    payload: UpsertMemberRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner)),
):
    existing = session.scalar(
        select(KnowledgeBaseMember).where(
            KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
            KnowledgeBaseMember.user_id == payload.user_id,
        )
    )
    if existing is not None:
        existing.role = payload.role
        session.commit()
        return {
            "knowledge_base_id": knowledge_base_id,
            "user_id": payload.user_id,
            "role": existing.role.value,
        }
    member = KnowledgeBaseMember(
        knowledge_base_id=knowledge_base_id,
        user_id=payload.user_id,
        role=payload.role,
    )
    session.add(member)
    session.commit()
    return {
        "knowledge_base_id": knowledge_base_id,
        "user_id": payload.user_id,
        "role": member.role.value,
    }


@router.delete("/{knowledge_base_id}/members/{user_id}", status_code=204)
def remove_kb_member(
    knowledge_base_id: str,
    user_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner)),
):
    member = session.scalar(
        select(KnowledgeBaseMember).where(
            KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
            KnowledgeBaseMember.user_id == user_id,
        )
    )
    if member is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    session.delete(member)
    session.commit()


@router.get("/{knowledge_base_id}/search")
def search_vector(
    knowledge_base_id: str,
    q: str = Query(min_length=1, max_length=200),
    top_k: int = Query(default=5, ge=1, le=20),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
    settings=Depends(get_settings),
):
    """Search only the explicitly configured isolated collection; never legacy RAG."""
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="查询内容不能为空")
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    if not settings.embedding_base_url or not settings.embedding_api_key:
        raise HTTPException(status_code=503, detail="隔离 embedding 服务未配置")
    if not settings.isolated_milvus_uri or not settings.isolated_milvus_collection:
        raise HTTPException(status_code=503, detail="隔离向量库未配置")
    try:
        embeddings = OpenAICompatibleEmbeddings(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
        )
        backend = IsolatedMilvusBackend(
            uri=settings.isolated_milvus_uri,
            collection_name=settings.isolated_milvus_collection,
            dimension=settings.embedding_dim,
        )
        hits = search_knowledge_base(
            session,
            knowledge_base_id=knowledge_base_id,
            query=query,
            embeddings=embeddings,
            backend=backend,
            dimension=settings.embedding_dim,
            embedding_model_id=settings.embedding_model,
            top_k=top_k,
        )
    except (KnowledgeEmbeddingError, KnowledgeVectorError, IsolatedMilvusError):
        raise HTTPException(status_code=502, detail="隔离检索失败") from None
    return [
        {
            "chunk_id": hit.chunk.id,
            "source_id": hit.source.id,
            "filename": hit.source.filename,
            "sequence": hit.chunk.sequence,
            "score": hit.score,
            "content": hit.chunk.content,
        }
        for hit in hits
    ]


@router.get("/{knowledge_base_id}/search-literal")
def search_literal(
    knowledge_base_id: str,
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    """Literal substring debugging; no BM25, vectors, reranking or model calls."""
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="查询内容不能为空")
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    rows = session.execute(
        select(KnowledgeChunk, KnowledgeSource.filename)
        .join(
            KnowledgeSource,
            KnowledgeChunk.source_id == KnowledgeSource.id,
        )
        .where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeChunk.content.contains(query, autoescape=True),
        )
        .order_by(KnowledgeSource.id, KnowledgeChunk.sequence)
        .limit(limit)
    ).all()
    return [
        {
            "chunk_id": chunk.id,
            "source_id": chunk.source_id,
            "filename": filename,
            "sequence": chunk.sequence,
            "content": chunk.content,
        }
        for chunk, filename in rows
    ]


@router.post("/{knowledge_base_id}/sources", status_code=201)
async def import_source(
    knowledge_base_id: str,
    file: UploadFile = File(...),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    """Import one bounded UTF-8 text file; never accepts server-side paths."""
    try:
        if session.get(KnowledgeBase, knowledge_base_id) is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        data = await file.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="文件过大")
        source = ingest_text_upload(
            session, knowledge_base_id=knowledge_base_id, filename=file.filename or "", data=data
        )
        result = {"id": source.id, "filename": source.filename}
        session.commit()
        return result
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="导入冲突") from exc
    except (ValueError, UnicodeError) as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail="文件无效或已存在") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        await file.close()


def authorize_pdf_import(token: str = Depends(oauth2_scheme)) -> tuple[str, str]:
    """Authenticate in a short-lived session, released before parser work."""
    with get_session_factory()() as session:
        user = get_current_user(token=token, session=session)
        if user.role != Role.admin:
            raise HTTPException(status_code=403, detail="权限不足")
        user_id = user.id
    return token, user_id


def persist_pdf_snapshot(
    knowledge_base_id: str, filename: str, snapshot, auth: tuple[str, str]
) -> dict:
    """Own all import database operations and the transaction in one worker."""
    with get_session_factory()() as session:
        try:
            token, initial_user_id = auth
            user = get_current_user(token=token, session=session)
            if user.id != initial_user_id:
                raise HTTPException(
                    status_code=401,
                    detail="无效或过期的凭据",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if user.role != Role.admin:
                raise HTTPException(status_code=403, detail="权限不足")
            if session.get(KnowledgeBase, knowledge_base_id) is None:
                raise HTTPException(status_code=404, detail="知识库不存在")
            source = ingest_validated_snapshot(
                session,
                knowledge_base_id=knowledge_base_id,
                filename=filename,
                source_sha256=snapshot.source_sha256,
                snapshot=snapshot,
            )
            result = {"id": source.id, "filename": source.filename}
            session.commit()
            return result
        except Exception:
            session.rollback()
            raise


@router.post("/{knowledge_base_id}/sources/pdf", status_code=201)
async def import_pdf_source(
    knowledge_base_id: str,
    file: UploadFile = File(...),
    auth: tuple[str, str] = Depends(authorize_pdf_import),
    settings=Depends(get_settings),
):
    """Opt-in isolated PDF import. Parser configuration is never client supplied."""
    try:
        if not settings.isolated_pdf_import_enabled:
            raise HTTPException(status_code=404, detail="PDF 导入未启用")
        if (
            not settings.isolated_pdf_proto_dir.strip()
            or not settings.isolated_pdf_grpc_address.strip()
            or (settings.isolated_pdf_grpc_token and not settings.isolated_pdf_grpc_tls)
        ):
            raise HTTPException(status_code=503, detail="PDF 解析服务未配置")
        data = await file.read(settings.isolated_pdf_max_bytes + 1)
        if len(data) > settings.isolated_pdf_max_bytes:
            raise HTTPException(status_code=413, detail="文件过大")
        try:
            snapshot = await run_in_threadpool(
                parse_pdf_upload, filename=file.filename or "", data=data, settings=settings
            )
        except ParseResponseError as exc:
            raise HTTPException(status_code=502, detail="PDF 解析服务返回无效结果") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="文件无效或导入失败") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail="PDF 解析失败") from exc
        try:
            return await run_in_threadpool(
                persist_pdf_snapshot, knowledge_base_id, file.filename or "", snapshot, auth
            )
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="导入冲突") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="文件无效或导入失败") from exc
    finally:
        await file.close()


@router.get("/{knowledge_base_id}/sources")
def list_sources(
    knowledge_base_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    if session.get(KnowledgeBase, knowledge_base_id) is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    rows = session.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
        .order_by(KnowledgeSource.id)
        .offset(offset)
        .limit(limit)
    ).all()
    # Never expose internal artifact paths, filesystem paths or source hashes.
    return [{"id": row.id, "filename": row.filename} for row in rows]


@router.get("/{knowledge_base_id}/sources/{source_id}/chunks")
def list_chunks(
    knowledge_base_id: str,
    source_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    source = session.scalar(
        select(KnowledgeSource.id).where(
            KnowledgeSource.id == source_id,
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    rows = session.scalars(
        select(KnowledgeChunk)
        .where(
            KnowledgeChunk.source_id == source_id,
        )
        .order_by(KnowledgeChunk.sequence)
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        {
            "id": row.id,
            "sequence": row.sequence,
            "content": row.content,
            "start_offset": row.start_offset,
            "end_offset": row.end_offset,
        }
        for row in rows
    ]
