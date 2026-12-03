"""
Milvus 向量存储：collection 管理、向量写入、删除、检索。
统一用 pymilvus 高层 MilvusClient —— 同一套 API 覆盖
Milvus Lite（uri="./milvus.db"）/ Standalone / Cloud，只有 uri 不同，代码零改动。
"""

import json
import logging
import math
from functools import lru_cache
from typing import Any

from pymilvus import DataType, Function, FunctionType, MilvusClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.services import embedding_factory
from backend.app.services.processor import document_lock
from backend.app.services.tokenizer_zh import tokenize_zh
from backend.db.models import ChunkRole, DocumentChunk, DocumentStatus, TechnicalDocument


class VectorIndexError(Exception):
    """向量化入库失败（embedding 调用失败 / Milvus 写入失败）。"""


@lru_cache
def get_milvus_client(uri: str) -> MilvusClient:
    """按 uri 惰性创建并缓存 MilvusClient 单例。"""
    return MilvusClient(uri=uri)


def ensure_collection(client: MilvusClient, settings: Settings) -> None:
    """幂等创建 collection（已存在则跳过）。

    v2 schema（docs/11）：
    - embedding：dense 向量（bge-m3, COSINE）——语义路
    - content_tokens：jieba 预分词文本（空格连接）——BM25 输入字段
    - sparse：BM25 Function 从 content_tokens 自动生成的稀疏向量（IP）——字面路
    - parent_id / parent_seq：子块所属父块坐标，检索后展开父块用（冗余自 MySQL）
    """
    name = settings.milvus_collection
    if client.has_collection(name):
        return

    # 建一个没有字段、不校验字段、其余参数可自定义的集合 Schema 对象
    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=36)
    schema.add_field("document_id", DataType.VARCHAR, max_length=36)
    schema.add_field("parent_id", DataType.VARCHAR, max_length=36)
    schema.add_field("seq", DataType.INT64)  # 子块在全文档的连续序号
    schema.add_field("parent_seq", DataType.INT64)  # 所属父块序号
    schema.add_field("content", DataType.VARCHAR, max_length=65535)
    schema.add_field(
        "content_tokens",
        DataType.VARCHAR,
        max_length=65535,
        enable_analyzer=True,  # BM25 输入字段必须开启
        analyzer_params={"tokenizer": "standard"},  # 已预分词，按空格切
    )
    schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=settings.embedding_dim)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)

    # BM25 Function：服务端在写入/查询时自动把 content_tokens 编码成 sparse 向量
    schema.add_function(
        Function(
            name="bm25_fn",  # Function requires an explicit name.
            function_type=FunctionType.BM25,
            input_field_names=["content_tokens"],
            output_field_names=["sparse"],
        )
    )
    # 返回一个用于承载多个字段索引规则的 IndexParams 对象
    index_params = client.prepare_index_params()
    index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
    index_params.add_index(
        # Milvus 3.0.2：BM25 Function 输出字段的索引 metric 必须是 "BM25"（docs/11 原文写 IP 会报
        # 1100: index metric type of BM25 function output field must be BM25）
        field_name="sparse",
        index_type="SPARSE_INVERTED_INDEX",
        metric_type="BM25",
    )

    client.create_collection(collection_name=name, schema=schema, index_params=index_params)


def delete_document_vectors(client: MilvusClient, collection: str, document_id: str) -> int:
    """删除某文档的全部向量（重处理前 / 软删除时）。"""
    res = client.delete(collection_name=collection, filter=f'document_id == "{document_id}"')
    return int(res.get("delete_count", 0)) if isinstance(res, dict) else 0


def index_document(
    session: Session,
    document: TechnicalDocument,
    *,
    settings: Settings | None = None,
) -> TechnicalDocument:
    with document_lock(session, document.id):
        session.refresh(document)
        return _index_document(session, document, settings=settings)


def _index_document(
    session: Session,
    document: TechnicalDocument,
    *,
    settings: Settings | None = None,
) -> TechnicalDocument:
    """把文档的 chunks 向量化后写入 Milvus，并把状态推进到 ready。

    前置：document_chunk 里已有该文档的分块（切分阶段产出，见 §5 processor.py）。
    """
    settings = settings or get_settings()
    chunks = list(
        session.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.document_id == document.id)
            .where(DocumentChunk.chunk_role == ChunkRole.child)
            .order_by(DocumentChunk.seq)
        ).all()
    )

    if not chunks:
        raise VectorIndexError("没有可向量化的子块（先执行切分，或存量文档未按父子块重处理）")

    if document.deleted_at is not None:
        raise VectorIndexError("文档已删除")
    document.status = DocumentStatus.pending
    session.commit()  # Publish isolation before any external writes.
    batch_size = settings.milvus_batch_size
    if batch_size <= 0:
        raise VectorIndexError("milvus_batch_size 必须为正数")
    expected = {
        chunk.id: {
            "id": chunk.id,
            "document_id": chunk.document_id,
            "parent_id": chunk.parent_id,
            "seq": chunk.seq,
            "parent_seq": _parent_seq_of(session, chunk.parent_id, document.id),
            "content": chunk.content,
        }
        for chunk in chunks
    }
    if any(row["parent_seq"] < 0 for row in expected.values()):
        raise VectorIndexError("子块父关系无效")
    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    embedder = embedding_factory.create_embedding(settings)
    checkpoint = document.indexed_chunk_count
    if not 0 <= checkpoint <= len(chunks):
        raise VectorIndexError("持久检查点越界")
    # Verify acknowledged batches survived; if not, safely replay all stable IDs.
    if checkpoint:
        present = _document_rows(client, settings, document.id)
        if any(present.get(c.id) != expected[c.id] for c in chunks[:checkpoint]):
            checkpoint = document.indexed_chunk_count = 0
            session.commit()
    for start in range(checkpoint, len(chunks), batch_size):
        session.refresh(document)
        if document.deleted_at is not None:
            raise VectorIndexError("文档已删除")
        batch = chunks[start : start + batch_size]
        vectors = embedder.embed_documents([chunk.content for chunk in batch])
        if len(vectors) != len(batch) or any(len(v) != settings.embedding_dim for v in vectors):
            raise VectorIndexError("embedding 返回的向量数量或维度与分块不一致")
        if any(
            not all(math.isfinite(value) for value in vector)
            or not any(value != 0 for value in vector)
            for vector in vectors
        ):
            raise VectorIndexError("embedding 返回非有限数或全零向量")
        rows = [
            {
                **expected[chunk.id],
                "content_tokens": tokenize_zh(chunk.content),
                "embedding": vector,
            }
            for chunk, vector in zip(batch, vectors, strict=True)
        ]
        # A timeout after the server writes is ambiguous: replay the same IDs via upsert.
        client.upsert(collection_name=settings.milvus_collection, data=rows)
        document.indexed_chunk_count = start + len(batch)
        session.commit()
    actual = _document_rows(client, settings, document.id)
    obsolete = set(actual) - set(expected)
    # Delete only positively identified IDs belonging to this document, never a collection
    # or document-wide delete. Retried cleanup is safe after ambiguous timeout.
    for start in range(0, len(obsolete), batch_size):
        ids = sorted(obsolete)[start : start + batch_size]
        client.delete(
            collection_name=settings.milvus_collection,
            filter=f"document_id == {json.dumps(document.id)} and id in {json.dumps(ids)}",
        )
    if _document_rows(client, settings, document.id) != expected:
        raise VectorIndexError("发布前强一致全量 ID/内容/父关系校验失败")
    session.refresh(document)
    if document.deleted_at is not None:
        raise VectorIndexError("文档已删除")
    document.status = DocumentStatus.ready
    document.error_message = None
    session.commit()
    session.refresh(document)
    return document


def _document_rows(
    client: MilvusClient,
    settings: Settings,
    document_id: str,
) -> dict[str, dict[str, Any]]:
    """Iterator avoids Milvus query-window limits on large documents; fail closed."""
    iterator = client.query_iterator(
        collection_name=settings.milvus_collection,
        filter=f"document_id == {json.dumps(document_id)}",
        output_fields=["id", "document_id", "parent_id", "seq", "parent_seq", "content"],
        batch_size=settings.milvus_batch_size,
        consistency_level="Strong",
    )
    rows: dict[str, dict[str, Any]] = {}
    try:
        while batch := iterator.next():
            for row in batch:
                if row["id"] in rows:
                    raise VectorIndexError("重复向量 ID")
                rows[row["id"]] = dict(row)
    finally:
        iterator.close()
    return rows


def _parent_seq_of(session: Session, parent_id: str | None, document_id: str) -> int:
    """取父块 seq；异常情况（父块行缺失）返回 -1 供排查。"""
    if parent_id is None:
        return -1
    row = session.get(DocumentChunk, parent_id)
    if row is None or row.chunk_role != ChunkRole.parent or row.document_id != document_id:
        return -1
    return row.seq


def index_document_by_id(session: Session, document_id: str) -> TechnicalDocument:
    """按 id 向量化入库（供 API/脚本复用）；失败置 failed 并重抛 VectorIndexError。"""
    document = session.get(TechnicalDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise VectorIndexError(f"文档 {document_id} 不存在或已删除")
    with document_lock(session, document_id):
        return _index_by_id_locked(session, document)


def _index_by_id_locked(session: Session, document: TechnicalDocument) -> TechnicalDocument:
    document_id = document.id
    try:
        return index_document(session, document)
    except Exception as exc:
        logging.getLogger(__name__).warning("Index failed; error_type=%s", type(exc).__name__)
        session.rollback()
        doc = session.get(TechnicalDocument, document_id)
        if doc is not None:
            doc.status = DocumentStatus.failed
            doc.error_message = "向量索引失败，请稍后重试或联系管理员"
            session.commit()
        raise VectorIndexError("向量索引失败，请稍后重试或联系管理员") from None


# 子块命中统一返回的字段集合：双路检索都要带回父块坐标，供父块展开用
_CHILD_OUTPUT_FIELDS = ["document_id", "parent_id", "seq", "parent_seq", "content"]


def dense_search(
    query_vector: list[float],
    limit: int,
    *,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """语义路：dense 向量 COSINE 检索子块。score 越大越相似。"""
    settings = settings or get_settings()
    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    results = client.search(
        collection_name=settings.milvus_collection,
        data=[query_vector],
        anns_field="embedding",
        limit=limit,
        output_fields=_CHILD_OUTPUT_FIELDS,
        search_params={"metric_type": "COSINE"},
    )
    hits = results[0] if results else []
    return [_hit_to_dict(hit) for hit in hits]


def sparse_search(
    query_tokens: str,
    limit: int,
    *,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """字面路：BM25 检索子块。query_tokens 必须是 tokenize_zh 的输出（与入库一致）。

    score 为 BM25 相关性（IP 度量下即 BM25 分），越大越相关。
    """
    settings = settings or get_settings()
    client = get_milvus_client(settings.milvus_uri)
    ensure_collection(client, settings)
    results = client.search(
        collection_name=settings.milvus_collection,
        data=[query_tokens],  # 传分词文本，服务端经 BM25 Function 自动编码
        anns_field="sparse",
        limit=limit,
        output_fields=_CHILD_OUTPUT_FIELDS,
        search_params={"metric_type": "BM25"},  # BM25 检索的度量必须是 BM25（与索引一致）
    )
    hits = results[0] if results else []
    return [_hit_to_dict(hit) for hit in hits]


def _hit_to_dict(hit: dict[str, Any]) -> dict[str, Any]:
    """Milvus 命中行 → 统一 dict 形状。"""
    return {
        "id": hit["id"],
        "document_id": hit["entity"]["document_id"],
        "parent_id": hit["entity"]["parent_id"],
        "seq": hit["entity"]["seq"],
        "parent_seq": hit["entity"]["parent_seq"],
        "content": hit["entity"]["content"],
        "score": hit["distance"],
    }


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
