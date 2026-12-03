"""Explicit, operator-run structured PDF ingestion on the existing SQL/Milvus pipeline."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

import fitz
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from backend.app.config import Settings, get_settings
from backend.app.services.chunker import ParentChunk
from backend.app.services.documents_service import DuplicateFile, save_upload
from backend.app.services.processor import _fingerprint, _replace_chunks, document_lock
from backend.app.services.structured_bundle import load_structured_bundle
from backend.app.services.structured_chunker import StructuredBlock, chunk_structured
from backend.app.services.vector_store import VectorIndexError, index_document
from backend.db.models import DocumentStatus, TechnicalDocument

CHUNK_RULE_VERSION = "structured-v2"
LEGACY_CHUNK_RULE_VERSION = "structured-v1"
CHUNK_RULE_VERSIONS = (CHUNK_RULE_VERSION, LEGACY_CHUNK_RULE_VERSION)


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _digest(data: object) -> str:
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_enrichment(source: Path | dict[str, str] | None, pdf_digest: str) -> dict[str, str]:
    """Normalize 方案A enrichment to {atom_id: description_text}, validating identity."""
    if source is None:
        return {}
    if isinstance(source, dict):
        return {
            k: (v if isinstance(v, str) else str(v.get("text", ""))).strip()
            for k, v in source.items()
            if (v if isinstance(v, str) else v.get("text"))
        }
    data = json.loads(source.read_text(encoding="utf-8"))
    document_key = data.get("document_key")
    if document_key and document_key != pdf_digest:
        raise ValueError("enrichment.json 的 document_key 与 PDF SHA-256 不匹配")
    result: dict[str, str] = {}
    for atom_id, record in data.get("descriptions", {}).items():
        text = record["text"] if isinstance(record, dict) else record
        if isinstance(text, str) and text.strip():
            result[atom_id] = text.strip()
    return result


def plan_structured_pdf(
    pdf: Path, bundle: Path, *, child_budget: int = 512, overlap: int | None = None,
    count_tokens: Callable[[str], int] | None = None, rule_version: str = CHUNK_RULE_VERSION,
    enrichment: Path | dict[str, str] | None = None,
) -> tuple[str, str, list[ParentChunk], dict[str, bytes]]:
    """Read/validate only; legacy artifacts establish identity by operator and page count."""
    if rule_version not in CHUNK_RULE_VERSIONS:
        raise ValueError(f"未知结构化切块版本: {rule_version}")
    v2 = rule_version == CHUNK_RULE_VERSION
    overlap = int(v2) if overlap is None else overlap
    blocks = (load_structured_bundle(bundle, preserve_captions=True)
              if v2 else load_structured_bundle(bundle))
    manifest = json.loads((bundle / "elements.json").read_text(encoding="utf-8"))
    if pdf.suffix.lower() != ".pdf":
        raise ValueError("结构化入口仅接受 PDF")
    pdf_digest = _sha256(pdf)
    if manifest.get("pdf_sha256") not in (None, pdf_digest):
        raise ValueError("结构包与 PDF 的 SHA-256 不匹配")
    if manifest.get("pdf_sha256") is None:
        original = str(manifest["pdf"]).replace("\\", "/").rsplit("/", 1)[-1]
        if pdf.name != original:
            raise ValueError("旧结构包没有源 PDF 哈希，要求文件名与解析记录一致")
    with fitz.open(pdf) as doc:
        if not doc.is_pdf or doc.page_count != manifest["page_count"]:
            raise ValueError("PDF 类型或页数与结构包不一致")
    if _sha256(pdf) != pdf_digest:
        raise ValueError("验证期间 PDF 已变更")
    blocks, assets = _collect_assets(bundle, blocks)
    if v2:
        from backend.app.services.pdf_document_model import build_document_graph
        from backend.app.services.structured_chunker_v2 import chunk_document_graph

        graph = build_document_graph(blocks, document_key=pdf_digest)
        descriptions = _load_enrichment(enrichment, pdf_digest)
        parents = chunk_document_graph(graph, child_budget=child_budget, overlap=overlap,
                                       count_tokens=count_tokens, enrichment=descriptions)
        if descriptions and not any(
            child.source_metadata.get("strategy") == "ai_description"
            for parent in parents for child in parent.children
        ):
            raise ValueError("enrichment 未匹配任何原子（结构包与 enrichment.json 不一致）")
    else:
        if enrichment:
            raise ValueError("enrichment 仅支持 structured-v2 规则")
        parents = chunk_structured(blocks, child_budget=child_budget, overlap=overlap,
                                   count_tokens=count_tokens)
    if not parents or not any(p.children for p in parents):
        raise ValueError("结构包没有可向量化的子块")
    return pdf_digest, _digest([asdict(b) for b in blocks]), parents, assets


def _collect_assets(root: Path, blocks: list[StructuredBlock]):
    assets: dict[str, bytes] = {}
    updated: list[StructuredBlock] = []
    for block in blocks:
        if block.kind == "image":
            path = (root / block.metadata["file"]).resolve(strict=True)
            if not path.is_relative_to(root.resolve()):
                raise ValueError("图片来源超出结构包")
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            asset_key = f"structured-assets/{digest}"
            assets[asset_key] = data
            block = replace(block, metadata={**block.metadata, "asset_key": asset_key})
        updated.append(block)
    return updated, assets


def _persist_assets(root: Path, assets: dict[str, bytes]) -> None:
    for key, data in assets.items():
        target = root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and _sha256(target) == target.name:
            continue
        with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            path = Path(temp.name)
            try:
                temp.write(data)
                temp.close()
                path.replace(target)
            finally:
                path.unlink(missing_ok=True)


def ingest_structured_pdf(
    session: Session, pdf: Path, bundle: Path, *, child_budget: int = 512,
    overlap: int | None = None, replace_existing: bool = False, settings: Settings | None = None,
    count_tokens: Callable[[str], int] | None = None, rule_version: str = CHUNK_RULE_VERSION,
    enrichment: Path | dict[str, str] | None = None,
) -> TechnicalDocument:
    """Prepare and index synchronously; rerun the same input to resume a failed batch."""
    settings = settings or get_settings()
    pdf_hash, bundle_digest, parents, assets = plan_structured_pdf(
        pdf, bundle, child_budget=child_budget, overlap=overlap, count_tokens=count_tokens,
        rule_version=rule_version, enrichment=enrichment,
    )
    document = session.scalar(select(TechnicalDocument).where(
        TechnicalDocument.content_hash == pdf_hash,
    ))
    if document is None:
        try:
            with pdf.open("rb") as source:
                document = save_upload(session, UploadFile(source, filename=pdf.name),
                                       None, None, settings=settings,
                                       structured_bundle_digest=bundle_digest,
                                       expected_content_hash=pdf_hash)
        except DuplicateFile as exc:
            document = session.get(TechnicalDocument, exc.args[0])
            if document is None:
                raise
    with document_lock(session, document.id):
        session.refresh(document)
        if document.deleted_at is not None or document.content_hash != pdf_hash:
            raise ValueError("源文档已删除或已变更")
        if document.structured_bundle_digest != bundle_digest and not replace_existing:
            raise ValueError("该 PDF 已有不同的入库结果；用 --replace 明确替换")
        stored = Path(document.stored_path)
        if _sha256(stored) != pdf_hash:
            raise ValueError("已存 PDF 与已验证输入的哈希不一致")
        effective_overlap = int(rule_version == CHUNK_RULE_VERSION) if overlap is None else overlap
        fingerprint = _digest([rule_version, _fingerprint(stored, "pdf", settings),
                               bundle_digest, child_budget, effective_overlap,
                               [asdict(parent) for parent in parents]])
        rebuild = document.processing_fingerprint != fingerprint or not document.chunk_count
        bump = document.processing_fingerprint is not None
        if rebuild and bump and not replace_existing:
            raise ValueError("切片或索引配置改变；用 --replace 明确重建索引")
        _persist_assets(settings.upload_path, assets)
        if rebuild:
            document.status = DocumentStatus.pending
            document.structured_bundle_digest = bundle_digest
            _replace_chunks(session, document, parents, fingerprint, bump_version=bump,
                            deterministic=True)
        try:
            return index_document(session, document, settings=settings)
        except Exception as exc:
            session.rollback()
            document.status = DocumentStatus.failed
            document.error_message = "结构化向量索引失败；请用相同参数重跑以续传"
            session.commit()
            raise VectorIndexError(document.error_message) from exc
