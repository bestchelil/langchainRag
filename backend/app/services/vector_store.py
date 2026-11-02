"""
Milvus 向量存储：collection 管理、向量写入、删除、检索。
统一用 pymilvus 高层 MilvusClient —— 同一套 API 覆盖
Milvus Lite（uri="./milvus.db"）/ Standalone / Cloud，只有 uri 不同，代码零改动。
"""

from functools import lru_cache
from typing import Any

from pymilvus import DataType, MilvusClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services import embedding_factory
from backend.db.models import DocumentChunk, DocumentStatus, PolicyDocument


class VectorIndexError(Exception):
    """向量化入库失败（embedding 调用失败 / Milvus 写入失败）。"""


@lru_cache
def get_milvus_client(uri: str) -> MilvusClient:
    """按 uri 惰性创建并缓存 MilvusClient 单例。"""
    return MilvusClient(uri=uri)


def ensure_collection(client: MilvusClient, settings: Settings) -> None:
    """幂等创建 collection（已存在则跳过）。"""
    name = settings.milvus_collection
    if client.has_collection(name):
        return

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=36)
    schema.add_field("document_id", DataType.VARCHAR, max_length=36)
    schema.add_field("seq", DataType.INT64)
    schema.add_field("content", DataType.VARCHAR, max_length=65535)
    schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=settings.embedding_dim)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")

    client.create_collection(collection_name=name, schema=schema, index_params=index_params)


def delete_document_vectors(client: MilvusClient, collection: str, document_id: str) -> int:
    """删除某文档的全部向量（重处理前 / 软删除时）。"""
    res = client.delete(collection_name=collection, filter=f'document_id == "{document_id}"')
    return int(res.get("delete_count", 0)) if isinstance(res, dict) else 0


def index_document(
    session: Session,
    document: PolicyDocument,
    *,
    settings: Settings | None = None,
) -> PolicyDocument:
    """把文档的 chunks 向量化后写入 Milvus，并把状态推进到 ready。

    前置：document_chunk 里已有该文档的分块（切分阶段产出，见 §5 processor.py）。
    """
    settings = settings or get_settings()
    chunks = list(
        session.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.document_id == document.id)
            .order_by(DocumentChunk.seq)
        ).all()
    )

    if not chunks:
        raise VectorIndexError("没有可向量化的分块（先执行切分）")

    embedder = embedding_factory.create_embedding(settings)
    vectors = embedder.embed_documents([c.content for c in chunks])
    if len(vectors) != len(chunks):
        raise VectorIndexError("embedding 返回的向量数量与分块数量不一致")

    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)

    # 重处理：先删旧向量，保证幂等（chunk id 每次重建会变，用 document_id 兜底删）
    delete_document_vectors(client, settings.milvus_collection, document.id)
    rows: list[dict[str, Any]] = []
    for chunk, vector in zip(chunks, vectors, strict=False):
        rows.append(
            {
                "id": chunk.id,
                "document_id": chunk.document_id,
                "seq": chunk.seq,
                "content": chunk.content,
                "embedding": vector,
            }
        )

    for start in range(0, len(rows), settings.milvus_batch_size):
        client.insert(
            collection_name=settings.milvus_collection,
            data=rows[start : start + settings.milvus_batch_size],
        )

    if document.status == DocumentStatus.ready:
        document.index_version += 1  # 重处理才升版本

    document.status = DocumentStatus.ready
    document.error_message = None
    session.commit()
    session.refresh(document)
    return document


def index_document_by_id(session: Session, document_id: str) -> PolicyDocument:
    """按 id 向量化入库（供 API/脚本复用）；失败置 failed 并重抛 VectorIndexError。"""
    document = session.get(PolicyDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise VectorIndexError(f"文档 {document_id} 不存在或已删除")
    try:
        return index_document(session, document)
    except Exception as exc:
        session.rollback()
        doc = session.get(PolicyDocument, document_id)
        if doc is not None:
            doc.status = DocumentStatus.failed
            doc.error_message = str(exc)[:1000]
            session.commit()
        if isinstance(exc, VectorIndexError):
            raise
        raise VectorIndexError(str(exc)) from exc


def search_chunks(
    query_text: str,
    top_k: int = 5,
    *,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """语义检索（验证用 + 下一阶段 /ask 的基础）。

    返回 [{"document_id","seq","content","score"}...]，score 为余弦相似度（COSINE 下越大越相似）。
    """

    settings = settings or get_settings()
    embedder = embedding_factory.create_embedding(settings)
    query_vector = embedder.embed_query(query_text)

    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    results = client.search(
        collection_name=settings.milvus_collection,
        data=[query_vector],
        limit=top_k,
        output_fields=["document_id", "seq", "content"],
    )
    hits = results[0] if results else []
    return [
        {
            "document_id": hit["entity"]["document_id"],
            "seq": hit["entity"]["seq"],
            "content": hit["entity"]["content"],
            "score": hit["distance"],
        }
        for hit in hits
    ]


def count_chunks(*, settings: Settings | None = None) -> int:
    """Milvus collection 里的分块总数（row_count），供看板总览。"""
    settings = settings or get_settings()
    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    stats = client.get_collection_stats(settings.milvus_collection)
    return int(stats.get("row_count", 0))


def list_chunks(
    *,
    limit: int = 20,
    offset: int = 0,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """从 Milvus 分页读取分块（不含 embedding 向量），供看板浏览。

    返回 [{"id", "document_id", "seq", "content"}...]。
    说明：Milvus query 不保证稳定排序，这里按默认（主键序）返回；
    “看板加载更多”场景足够用，如需强一致翻页应改为 order_by / 游标。
    """
    settings = settings or get_settings()
    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    rows = client.query(
        collection_name=settings.milvus_collection,
        filter="",
        output_fields=["id", "document_id", "seq", "content"],
        limit=limit,
        offset=offset,
    )
    return [
        {
            "id": row["id"],
            "document_id": row["document_id"],
            "seq": row["seq"],
            "content": row["content"],
        }
        for row in rows
    ]
