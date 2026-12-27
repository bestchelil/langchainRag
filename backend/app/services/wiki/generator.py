"""Auto-Wiki 两阶段增量维基生成服务（Pass 1 内容与证据生成 + Pass 2 目录与内链收敛）。"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import defaultdict, deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import Connection, select, text
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.core.ports import LLMProvider
from backend.app.services.chunker import filter_informative_chunks
from backend.app.services.jobs import JobCancelledError
from backend.app.services.wiki.evidence import sync_page_evidence
from backend.app.services.wiki.linkify import rebuild_kb_links
from backend.app.services.wiki.store import (
    WikiShrinkGuardError,
    create_page,
    edit_page,
    ensure_folder_chain,
    move_page_to_folder,
    slugify,
)
from backend.db.graph_models import KgEntity, KgEntityEvidence, KgRelation
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource
from backend.db.wiki_models import WikiPage

logger = logging.getLogger(__name__)

_WIKI_LOCKS_GUARD = threading.Lock()
_ACTIVE_WIKI_LOCKS: set[str] = set()

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_START_RE = re.compile(r"^```(?:json)?\s*\{", re.IGNORECASE)
_WIKI_ENTITY_NOISE_NAMES = frozenset(
    {
        "cmd",
        "setup",
        "loop",
        "main",
        "buf",
        "ret",
        "tmp",
        "val",
        "idx",
        "cnt",
        "flag",
    }
)
_BOILERPLATE_SOURCE_RE = re.compile(
    r"(版权所有|修订历史|第一次发布|联系电话|传真|免责声明|保密声明|目录\s*\n)",
    re.IGNORECASE,
)
_PROTOCOL_TERMS_RE = re.compile(
    r"^(iic|i2c|spi|uart|usart|usb|can|i2s|wifi|wi-fi|bluetooth|ble|http|https|tcp|udp|mqtt|ip|gpio|pwm|adc|dac|sdio|dma|jtag|grpc|rest|sql)$",
    re.IGNORECASE,
)
_ORG_TERMS_RE = re.compile(
    r"(公司|科技|电子|集团|实验室|大学|学院|研究院|协会|基金|组织|厂商|部门|委员会)",
    re.IGNORECASE,
)
_FILE_EXT_RE = re.compile(
    r"\.(txt|c|h|cpp|hpp|py|md|pdf|docx?|xlsx?|pptx?|json|yaml|yml|xml|cmake|csv|bin|elf|ino)$",
    re.IGNORECASE,
)
_FUNC_LIKE_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+\(?\)?$")
_PRODUCT_LIKE_RE = re.compile(
    r"(开发板|传感器|模块|芯片|摄像头|屏幕|flash|psram|平台|系统|设备|仪器|产品|套件|工具)",
    re.IGNORECASE,
)
_GRANULARITY_ENTITY_LIMITS: dict[str, int] = {
    "concise": 5,
    "standard": 12,
    "deep": 24,
}


class WikiBusyError(RuntimeError):
    """知识库正在执行另一项 Auto-Wiki 生成任务。"""


@dataclass
class WikiIngestStats:
    """单次 Auto-Wiki 生成/增量刷新的统计结果。"""

    created_pages: int = 0
    updated_pages: int = 0
    skipped_human_edited: int = 0
    failed_pages: int = 0
    linked_pages: int = 0
    stale_refreshed: int = 0
    pages_touched: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_wiki_config(
    kb: KnowledgeBase | None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """合并 KnowledgeBase.retrieval_config 与全局 Settings 的 Wiki 开关配置。"""
    resolved_settings = settings or get_settings()
    cfg = dict(kb.retrieval_config or {}) if kb is not None else {}
    default_enabled = bool(getattr(resolved_settings, "kb_default_wiki_enabled", False))
    granularity = str(cfg.get("wiki_granularity") or "standard").strip().lower()
    if granularity not in _GRANULARITY_ENTITY_LIMITS:
        granularity = "standard"
    language = str(cfg.get("wiki_language") or "zh-CN").strip() or "zh-CN"
    return {
        "wiki_enabled": bool(cfg.get("wiki_enabled", default_enabled)),
        "wiki_granularity": granularity,
        "wiki_language": language,
        "wiki_auto_sync": bool(cfg.get("wiki_auto_sync", True)),
    }


def is_wiki_enabled_for_kb(
    kb: KnowledgeBase | None,
    settings: Settings | None = None,
) -> bool:
    return bool(get_wiki_config(kb, settings)["wiki_enabled"])


def is_wiki_auto_sync_enabled_for_kb(
    kb: KnowledgeBase | None,
    settings: Settings | None = None,
) -> bool:
    cfg = get_wiki_config(kb, settings)
    return bool(cfg["wiki_enabled"] and cfg["wiki_auto_sync"])


@contextmanager
def wiki_kb_lock(session: Session, knowledge_base_id: str) -> Iterator[None]:
    """按知识库粒度获取互斥锁（MySQL 使用独立 AUTOCOMMIT 连接持有 GET_LOCK，避免回滚后锁泄漏）。"""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    lock_key = f"wiki_kb_{knowledge_base_id}"[:64]

    if dialect_name == "mysql":
        engine = bind.engine if isinstance(bind, Connection) else bind
        with engine.connect() as lock_conn:
            ac_conn = lock_conn.execution_options(isolation_level="AUTOCOMMIT")
            acquired = ac_conn.execute(
                text("SELECT GET_LOCK(:lock_key, 0)"),
                {"lock_key": lock_key},
            ).scalar()
            if acquired != 1:
                raise WikiBusyError(f"knowledge_base {knowledge_base_id} wiki task is busy")
            try:
                yield
            except Exception:
                session.rollback()
                raise
            finally:
                try:
                    ac_conn.execute(
                        text("SELECT RELEASE_LOCK(:lock_key)"),
                        {"lock_key": lock_key},
                    )
                except Exception:
                    logger.warning(
                        "释放 Wiki MySQL 锁失败 kb=%s", knowledge_base_id
                    )
        return

    with _WIKI_LOCKS_GUARD:
        if knowledge_base_id in _ACTIVE_WIKI_LOCKS:
            raise WikiBusyError(f"knowledge_base {knowledge_base_id} wiki task is busy")
        _ACTIVE_WIKI_LOCKS.add(knowledge_base_id)
    try:
        yield
    finally:
        with _WIKI_LOCKS_GUARD:
            _ACTIVE_WIKI_LOCKS.discard(knowledge_base_id)


def _decode_json_string_fragment(raw: str) -> str:
    """安全还原截断 JSON 字符串字段中的常见转义字符。"""
    return (
        raw.replace(r"\"", '"')
        .replace(r"\\", "\\")
        .replace(r"\n", "\n")
        .replace(r"\r", "\r")
        .replace(r"\t", "\t")
        .strip()
    )


def _salvage_truncated_json_page(
    stripped: str,
    *,
    default_title: str,
    default_summary: str,
    default_aliases: Sequence[str] = (),
) -> tuple[str, str, str, list[str]] | None:
    """从被 max_tokens 截断的 JSON 输出中抢救 title/summary/content；失败返回 None。"""
    title_m = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', stripped)
    summary_m = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', stripped)
    content_m = re.search(r'"content"\s*:\s*"((?:[^"\\]|\\.)*)', stripped, re.DOTALL)
    if not content_m:
        return None
    content = _decode_json_string_fragment(content_m.group(1))
    if len(content) < 40:
        return None
    title = (
        _decode_json_string_fragment(title_m.group(1))[:512] if title_m else default_title
    ) or default_title
    summary = (
        _decode_json_string_fragment(summary_m.group(1))[:1000]
        if summary_m
        else default_summary
    ) or default_summary
    aliases_list = list(default_aliases)
    aliases_m = re.search(r'"aliases"\s*:\s*\[([^\]]*)\]', stripped, re.DOTALL)
    if aliases_m:
        parsed_aliases = [
            _decode_json_string_fragment(m.group(1))[:120]
            for m in re.finditer(r'"((?:[^"\\]|\\.)*)"', aliases_m.group(1))
        ]
        aliases_list = [a for a in parsed_aliases if a]
    return title, summary, content, aliases_list


def _is_noisy_wiki_entity_name(
    name: str, *, extra_noise_terms: Sequence[str] = ()
) -> bool:
    """过滤单字符、纯符号/数字以及通用代码模板变量名；支持按配置追加领域噪音词。"""
    clean = (name or "").strip()
    if len(clean) < 2:
        return True
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", clean):
        return True
    lower = clean.lower()
    if lower in _WIKI_ENTITY_NOISE_NAMES:
        return True
    return lower in {str(term).strip().lower() for term in extra_noise_terms if str(term).strip()}


def _infer_entity_folder_type(entity_name: str, entity_type: str | None) -> str:
    """当 single_stage 模式下 entity_type 缺失或泛化为 Concept 时，按轻量规则归类二级目录。"""
    raw_type = (entity_type or "").strip()
    if raw_type and raw_type.lower() != "concept":
        return raw_type[:40]
    clean = (entity_name or "").strip()
    if _FILE_EXT_RE.search(clean):
        return "Resource"
    if _PROTOCOL_TERMS_RE.match(clean):
        return "Protocol"
    if _ORG_TERMS_RE.search(clean):
        return "Organization"
    if _FUNC_LIKE_RE.match(clean):
        return "Operation"
    if _PRODUCT_LIKE_RE.search(clean):
        return "Product"
    return "Concept"


def _select_source_summary_chunks(
    curated_chunks: Sequence[KnowledgeChunk],
    *,
    limit: int = 6,
    extra_boilerplate_patterns: Sequence[str] = (),
) -> list[KnowledgeChunk]:
    """整篇均匀抽样文档概览片段，并在正文充足时跳过封面/修订/版权等通用样板页。"""
    if len(curated_chunks) <= limit:
        return list(curated_chunks)
    extra_res = []
    for pat in extra_boilerplate_patterns:
        raw = str(pat or "").strip()
        if not raw:
            continue
        try:
            extra_res.append(re.compile(raw, re.IGNORECASE))
        except re.error:
            continue

    def _is_boilerplate(text: str) -> bool:
        if _BOILERPLATE_SOURCE_RE.search(text):
            return True
        return any(rx.search(text) for rx in extra_res)

    body_chunks = [ch for ch in curated_chunks if not _is_boilerplate(ch.content or "")]
    pool = body_chunks if len(body_chunks) >= limit else list(curated_chunks)
    total = len(pool)
    if total <= limit:
        return pool
    if limit == 1:
        return [pool[0]]
    chosen: list[KnowledgeChunk] = []
    seen_idx: set[int] = set()
    for i in range(limit):
        idx = round(i * (total - 1) / (limit - 1))
        if idx not in seen_idx:
            seen_idx.add(idx)
            chosen.append(pool[idx])
    return chosen


def _parse_llm_page_output(
    raw_text: str,
    *,
    default_title: str,
    default_summary: str,
    default_aliases: Sequence[str] = (),
) -> tuple[str, str, str, list[str]]:
    """解析 LLM 输出的 JSON 或 Markdown 文本；拦截未闭合/截断 JSON 防止原始源码污染正文。"""
    stripped = (raw_text or "").strip()
    if not stripped:
        raise ValueError("LLM 返回空维基正文")

    json_candidate: str | None = None
    looks_like_json = False
    match = _JSON_BLOCK_RE.search(stripped)
    if match:
        json_candidate = match.group(1)
        looks_like_json = True
    elif _JSON_FENCE_START_RE.match(stripped):
        looks_like_json = True
    elif stripped.startswith("{") and stripped.endswith("}"):
        json_candidate = stripped
        looks_like_json = True
    elif stripped.startswith("{") and '"content"' in stripped[:1200]:
        looks_like_json = True

    if json_candidate is not None:
        try:
            payload = json.loads(json_candidate)
            if isinstance(payload, dict):
                title = str(payload.get("title") or default_title).strip()[:512] or default_title
                summary = (
                    str(payload.get("summary") or default_summary).strip()[:1000]
                    or default_summary
                )
                content = str(payload.get("content") or "").strip()
                raw_aliases = payload.get("aliases")
                aliases = (
                    [str(a).strip()[:120] for a in raw_aliases if str(a).strip()]
                    if isinstance(raw_aliases, list)
                    else list(default_aliases)
                )
                if content:
                    return title, summary, content, aliases
        except json.JSONDecodeError:
            pass

    if looks_like_json:
        salvaged = _salvage_truncated_json_page(
            stripped,
            default_title=default_title,
            default_summary=default_summary,
            default_aliases=default_aliases,
        )
        if salvaged is not None:
            return salvaged
        raise ValueError("LLM 返回的 JSON 输出被截断或格式非法，已拒绝写入原始 JSON")

    first_para = next(
        (line.lstrip("# ").strip() for line in stripped.splitlines() if line.strip()),
        default_summary,
    )
    if len(stripped) < 30 or stripped in {"{", "}", "[", "]"}:
        raise ValueError(f"LLM 返回的维基正文过短（len={len(stripped)}），已拒绝入库")
    return default_title, first_para[:280], stripped, list(default_aliases)


def _generate_with_llm(
    llm: LLMProvider,
    *,
    prompt: str,
    default_title: str,
    default_summary: str,
    default_aliases: Sequence[str] = (),
    language: str = "zh-CN",
) -> tuple[str, str, str, list[str]]:
    messages = [
        {
            "role": "system",
            "content": (
                f"你是一名严谨的企业级知识维基架构师，请使用 {language} 撰写结构化 Markdown 词条。"
                "仅依据给定的来源片段与知识图谱事实编写，严禁编造未出现的事实。"
                '请优先返回 JSON：{"title": str, "summary": str, '
                '"aliases": list[str], "content": str}。'
            ),
        },
        {"role": "user", "content": prompt},
    ]
    raw = llm.generate(messages)
    return _parse_llm_page_output(
        raw,
        default_title=default_title,
        default_summary=default_summary,
        default_aliases=default_aliases,
    )


def _build_source_fallback_markdown(
    src: KnowledgeSource,
    chunks: Sequence[KnowledgeChunk],
    entity_names: Sequence[str],
) -> tuple[str, str, str]:
    title = f"{src.filename} 文档概览"
    summary = f"基于来源文档 {src.filename} 的核心切片提炼的概览词条。"
    lines: list[str] = [f"# {title}", "", "## 核心要点", ""]
    for idx, ch in enumerate(chunks[:6], start=1):
        snippet = " ".join(ch.content.strip().split())
        if len(snippet) > 260:
            snippet = f"{snippet[:257]}..."
        lines.append(f"- **片段 {idx}**（p.{ch.page or 1}）：{snippet}")
    if entity_names:
        lines.extend(["", "## 涉及实体与概念", ""])
        for name in entity_names[:10]:
            lines.append(f"- [[{slugify(name)}]]（{name}）")
    return title, summary, "\n".join(lines)


def _build_entity_fallback_markdown(
    entity: KgEntity,
    relations: Sequence[KgRelation],
    entity_name_by_id: dict[str, str],
    chunks: Sequence[KnowledgeChunk],
) -> tuple[str, str, str]:
    summary = (entity.description or "").strip() or (
        f"{entity.name}（{entity.entity_type}）在知识库中有 "
        f"{len(chunks)} 条关联证据与 {len(relations)} 条关系。"
    )
    lines: list[str] = [f"# {entity.name}", "", "## 定义与说明", "", summary, ""]
    if relations:
        lines.extend(["## 关联关系", ""])
        for rel in relations[:10]:
            src_name = entity_name_by_id.get(rel.source_entity_id, entity.name)
            tgt_name = entity_name_by_id.get(rel.target_entity_id, "")
            if not tgt_name:
                continue
            lines.append(
                f"- `{src_name}` --[{rel.relation_type} (w={rel.weight:.2f})]--> `{tgt_name}`"
            )
        lines.append("")
    if chunks:
        lines.extend(["## 原文依据", ""])
        for idx, ch in enumerate(chunks[:5], start=1):
            snippet = " ".join(ch.content.strip().split())[:220]
            lines.append(f"{idx}. {snippet}")
    return entity.name, summary[:1000], "\n".join(lines)


def _upsert_generated_page(
    session: Session,
    *,
    knowledge_base_id: str,
    slug: str,
    page_type: str,
    title: str,
    summary: str,
    content: str,
    aliases: Sequence[str],
    folder_labels: Sequence[str],
    chunk_ids: Sequence[str],
    entity_id_by_chunk: dict[str, str] | None,
    default_entity_id: str | None,
    target_status: str,
    refresh_stale_only: bool,
    stats: WikiIngestStats,
) -> WikiPage | None:
    existing = session.scalar(
        select(WikiPage).where(
            WikiPage.knowledge_base_id == knowledge_base_id,
            WikiPage.slug == slug,
        )
    )
    folder = ensure_folder_chain(
        session, knowledge_base_id=knowledge_base_id, path_labels=folder_labels
    )

    if existing is not None:
        if existing.human_edited:
            # 严禁覆盖人工精修词条，仅标脏提示更新
            if existing.status != "stale":
                existing.status = "stale"
                session.flush()
            stats.skipped_human_edited += 1
            return existing

        if refresh_stale_only and existing.status != "stale":
            return existing

        was_stale = existing.status == "stale"
        try:
            page = edit_page(
                session,
                knowledge_base_id=knowledge_base_id,
                page_id=existing.id,
                expected_version=existing.version,
                title=title,
                content=content,
                summary=summary,
                aliases=aliases,
                edit_source="pipeline",
                status=target_status,
            )
        except WikiShrinkGuardError as exc:
            logger.warning("Wiki 防缩水校验阻止更新 slug=%s：%s", slug, exc)
            stats.failed_pages += 1
            return existing

        if page.folder_id != folder.id:
            move_page_to_folder(
                session, knowledge_base_id=knowledge_base_id, slug=page.slug, folder_id=folder.id
            )
        sync_page_evidence(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page.id,
            chunk_ids=chunk_ids,
            entity_id_by_chunk=entity_id_by_chunk,
            default_entity_id=default_entity_id,
        )
        stats.updated_pages += 1
        if was_stale:
            stats.stale_refreshed += 1
        stats.pages_touched.append(page.slug)
        return page

    page = create_page(
        session,
        knowledge_base_id=knowledge_base_id,
        title=title,
        content=content,
        slug=slug,
        page_type=page_type,
        summary=summary,
        folder_id=folder.id,
        aliases=aliases,
        edit_source="pipeline",
        status=target_status,
        chunk_ids=chunk_ids,
        default_entity_id=default_entity_id,
    )
    if entity_id_by_chunk:
        sync_page_evidence(
            session,
            knowledge_base_id=knowledge_base_id,
            page_id=page.id,
            chunk_ids=chunk_ids,
            entity_id_by_chunk=entity_id_by_chunk,
            default_entity_id=default_entity_id,
        )
    stats.created_pages += 1
    stats.pages_touched.append(page.slug)
    return page


def _iter_ordered_llm_results(
    items: Sequence[Any],
    *,
    llm: LLMProvider | None,
    concurrency: int,
    build_prompt: Callable[[Any], str],
    default_meta: Callable[[Any], tuple[str, str, list[str]]],
    language: str,
    check_cancel_fn: Callable[[], None] | None = None,
) -> Iterator[tuple[Any, tuple[str, str, str, list[str]] | None, Exception | None]]:
    """按原顺序产出页面生成结果：concurrency>1 时仅并发 LLM，支持取消快速轮询退出。"""
    if llm is None or not items:
        for item in items:
            if check_cancel_fn is not None:
                check_cancel_fn()
            yield item, None, None
        return

    workers = max(1, min(int(concurrency or 1), len(items)))

    def _call(item: Any) -> tuple[str, str, str, list[str]]:
        d_title, d_summary, d_aliases = default_meta(item)
        return _generate_with_llm(
            llm,
            prompt=build_prompt(item),
            default_title=d_title,
            default_summary=d_summary,
            default_aliases=d_aliases,
            language=language,
        )

    if workers <= 1 or len(items) <= 1:
        for item in items:
            if check_cancel_fn is not None:
                check_cancel_fn()
            try:
                yield item, _call(item), None
            except Exception as exc:
                yield item, None, exc
        return

    window = min(len(items), max(workers, workers * 2))
    executor = ThreadPoolExecutor(max_workers=workers)
    pending: deque[tuple[Any, Future[tuple[str, str, str, list[str]]]]] = deque()
    next_idx = 0
    aborted = False
    try:
        while next_idx < len(items) and len(pending) < window:
            if check_cancel_fn is not None:
                check_cancel_fn()
            it = items[next_idx]
            pending.append((it, executor.submit(_call, it)))
            next_idx += 1

        while pending:
            it, fut = pending.popleft()
            res: tuple[str, str, str, list[str]] | None = None
            err: Exception | None = None
            while True:
                if check_cancel_fn is not None:
                    check_cancel_fn()
                try:
                    res = fut.result(timeout=0.5)
                    break
                except FuturesTimeoutError:
                    continue
                except Exception as exc:
                    err = exc
                    break
            yield it, res, err
            while next_idx < len(items) and len(pending) < window:
                if check_cancel_fn is not None:
                    check_cancel_fn()
                nit = items[next_idx]
                pending.append((nit, executor.submit(_call, nit)))
                next_idx += 1
    except BaseException:
        aborted = True
        for _, fut in pending:
            fut.cancel()
        raise
    finally:
        executor.shutdown(wait=not aborted, cancel_futures=aborted)


def ingest_kb_wiki(
    session: Session,
    *,
    knowledge_base_id: str,
    llm: LLMProvider | None = None,
    source_ids: Sequence[str] | None = None,
    granularity: str = "standard",
    language: str = "zh-CN",
    refresh_stale_only: bool = False,
    publish_generated: bool = True,
    concurrency: int = 1,
    commit_per_page: bool = False,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    check_cancel_fn: Callable[[], None] | None = None,
) -> WikiIngestStats:
    """两阶段生成/刷新指定知识库的 Auto-Wiki 页面并收敛双向内链与索引。"""
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise LookupError("知识库不存在")

    try:
        cfg_obj: Settings | None = get_settings()
    except Exception:
        cfg_obj = None
    kb_cfg = dict(kb.retrieval_config or {}) if isinstance(kb.retrieval_config, dict) else {}
    extra_noise_terms = [
        *list(getattr(cfg_obj, "wiki_noise_terms", ()) or ()),
        *list(kb_cfg.get("wiki_noise_terms") or ()),
    ]
    extra_boilerplate_patterns = [
        *list(getattr(cfg_obj, "wiki_boilerplate_patterns", ()) or ()),
        *list(kb_cfg.get("wiki_boilerplate_patterns") or ()),
    ]

    resolved_granularity = granularity if granularity in _GRANULARITY_ENTITY_LIMITS else "standard"
    target_status = "published" if publish_generated else "draft"
    stats = WikiIngestStats()

    with wiki_kb_lock(session, knowledge_base_id):
        source_stmt = select(KnowledgeSource).where(
            KnowledgeSource.knowledge_base_id == knowledge_base_id,
            KnowledgeSource.status == "ready",
        )
        if source_ids:
            source_stmt = source_stmt.where(KnowledgeSource.id.in_(list(source_ids)))
        ready_sources = list(
            session.scalars(source_stmt.order_by(KnowledgeSource.created_at.asc())).all()
        )
        all_ready_source_ids = set(
            session.scalars(
                select(KnowledgeSource.id).where(
                    KnowledgeSource.knowledge_base_id == knowledge_base_id,
                    KnowledgeSource.status == "ready",
                )
            ).all()
        )
        if not ready_sources:
            stats.linked_pages = rebuild_kb_links(
                session, knowledge_base_id=knowledge_base_id, apply_linkify=False
            )
            return stats

        target_source_ids = [s.id for s in ready_sources]
        chunks = list(
            session.scalars(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.source_id.in_(list(all_ready_source_ids)))
                .order_by(KnowledgeChunk.source_id.asc(), KnowledgeChunk.sequence.asc())
            ).all()
        )
        chunk_by_id: dict[str, KnowledgeChunk] = {c.id: c for c in chunks}
        chunks_by_source: dict[str, list[KnowledgeChunk]] = defaultdict(list)
        for ch in chunks:
            chunks_by_source[ch.source_id].append(ch)
        for src_id, src_chunks in chunks_by_source.items():
            child_only = [c for c in src_chunks if c.chunk_role == "child"]
            if child_only:
                chunks_by_source[src_id] = child_only

        entities = list(
            session.scalars(
                select(KgEntity)
                .where(KgEntity.knowledge_base_id == knowledge_base_id)
                .order_by(KgEntity.name.asc())
            ).all()
        )
        entity_name_by_id = {e.id: e.name for e in entities}

        ev_rows = list(
            session.scalars(
                select(KgEntityEvidence).where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id
                )
            ).all()
        )
        chunk_ids_by_entity: dict[str, list[str]] = defaultdict(list)
        entities_by_source: dict[str, list[str]] = defaultdict(list)
        for ev in ev_rows:
            if ev.source_id not in all_ready_source_ids:
                continue
            if ev.chunk_id not in chunk_by_id:
                continue
            if ev.chunk_id not in chunk_ids_by_entity[ev.entity_id]:
                chunk_ids_by_entity[ev.entity_id].append(ev.chunk_id)
            name = entity_name_by_id.get(ev.entity_id)
            if name and name not in entities_by_source[ev.source_id]:
                entities_by_source[ev.source_id].append(name)

        # 兼容仅有旧字段 source_chunk_ids 而未写 evidence 行的测试夹具
        for ent in entities:
            if not chunk_ids_by_entity.get(ent.id) and ent.source_chunk_ids:
                for cid in ent.source_chunk_ids:
                    if cid in chunk_by_id and cid not in chunk_ids_by_entity[ent.id]:
                        chunk_ids_by_entity[ent.id].append(cid)
                        ch = chunk_by_id[cid]
                        if ent.name not in entities_by_source[ch.source_id]:
                            entities_by_source[ch.source_id].append(ent.name)

        relations = list(
            session.scalars(
                select(KgRelation).where(KgRelation.knowledge_base_id == knowledge_base_id)
            ).all()
        )
        relations_by_entity: dict[str, list[KgRelation]] = defaultdict(list)
        for rel in relations:
            relations_by_entity[rel.source_entity_id].append(rel)
            relations_by_entity[rel.target_entity_id].append(rel)

        # 按证据频次与关系度降序排列，保证核心实体优先生成词条
        entities.sort(
            key=lambda e: (
                len(relations_by_entity.get(e.id, [])) + len(chunk_ids_by_entity.get(e.id, [])),
                e.name,
            ),
            reverse=True,
        )

        # 提前计算选中的实体列表与总步数，确保前端从一开始就有准确的阶段总进度
        entity_limit = _GRANULARITY_ENTITY_LIMITS[resolved_granularity]
        selected_entities: list[KgEntity] = []
        seen_entity_slugs: set[str] = set()
        target_source_set = set(target_source_ids)
        for ent in entities:
            if _is_noisy_wiki_entity_name(ent.name, extra_noise_terms=extra_noise_terms):
                continue
            ent_slug_candidate = slugify(ent.name)
            if ent_slug_candidate in seen_entity_slugs:
                continue
            ent_chunk_ids = chunk_ids_by_entity.get(ent.id, [])
            if source_ids:
                touches_target = any(
                    chunk_by_id[cid].source_id in target_source_set
                    for cid in ent_chunk_ids
                    if cid in chunk_by_id
                )
                if not touches_target and ent_chunk_ids:
                    continue
            seen_entity_slugs.add(ent_slug_candidate)
            selected_entities.append(ent)
            if len(selected_entities) >= entity_limit:
                break

        total_steps = len(ready_sources) + len(selected_entities) + 1
        step_done = 0

        def _emit(stage: str, msg: str, *, force: bool = False) -> None:
            if on_progress is not None:
                on_progress(
                    {
                        "stage": stage,
                        "current": step_done,
                        "total": total_steps,
                        "message": msg,
                        "force": force,
                        "created_pages": stats.created_pages,
                        "updated_pages": stats.updated_pages,
                        "skipped_human_edited": stats.skipped_human_edited,
                        "failed_pages": stats.failed_pages,
                    }
                )

        # Pass 1A: 为每个 ready 来源生成/刷新 summary 页面（提前跳过 human_edited 与非 stale）
        pending_sources: list[dict[str, Any]] = []
        for src_idx, src in enumerate(ready_sources, start=1):
            src_chunks = chunks_by_source.get(src.id, [])
            if not src_chunks:
                step_done += 1
                continue
            src_slug = f"source-{slugify(src.filename)[:36]}-{src.id[:6]}"
            existing_src_page = session.scalar(
                select(WikiPage).where(
                    WikiPage.knowledge_base_id == knowledge_base_id,
                    WikiPage.slug == src_slug,
                )
            )
            if existing_src_page is not None and existing_src_page.human_edited:
                if existing_src_page.status != "stale":
                    existing_src_page.status = "stale"
                    session.flush()
                stats.skipped_human_edited += 1
                step_done += 1
                continue
            if (
                refresh_stale_only
                and existing_src_page is not None
                and existing_src_page.status != "stale"
            ):
                step_done += 1
                continue

            src_entities = entities_by_source.get(src.id, [])
            curated_src_chunks = filter_informative_chunks(
                src_chunks,
                get_text=lambda c: c.content or "",
                min_chars=30,
                dedupe=True,
            )
            summary_chunks = _select_source_summary_chunks(
                curated_src_chunks,
                limit=6,
                extra_boilerplate_patterns=extra_boilerplate_patterns,
            )
            fb_title, fb_summary, fb_content = _build_source_fallback_markdown(
                src, summary_chunks, src_entities
            )
            excerpt = "\n\n".join(
                f"[片段 {idx}] {ch.content.strip()[:500]}"
                for idx, ch in enumerate(summary_chunks, start=1)
            )
            prompt = (
                f"请为知识库文档《{src.filename}》编写结构化文档概览页（granularity={resolved_granularity}）。\n"
                f"已知关联实体：{', '.join(src_entities[:12]) or '暂无'}\n"
                f"核心片段：\n{excerpt}"
            )
            pending_sources.append(
                {
                    "idx": src_idx,
                    "src": src,
                    "slug": src_slug,
                    "chunks": summary_chunks,
                    "fb_title": fb_title,
                    "fb_summary": fb_summary,
                    "fb_content": fb_content,
                    "aliases": [src.filename],
                    "prompt": prompt,
                }
            )

        for pos, (item, llm_res, llm_exc) in enumerate(
            _iter_ordered_llm_results(
                pending_sources,
                llm=llm,
                concurrency=concurrency,
                build_prompt=lambda x: str(x["prompt"]),
                default_meta=lambda x: (
                    str(x["fb_title"]),
                    str(x["fb_summary"]),
                    list(x["aliases"]),
                ),
                language=language,
                check_cancel_fn=check_cancel_fn,
            ),
            start=1,
        ):
            src = item["src"]
            _emit(
                "wiki_source",
                f"文档概览 ({item['idx']}/{len(ready_sources)})：{src.filename}",
                force=(pos == 1),
            )
            if llm_exc is not None:
                if isinstance(llm_exc, JobCancelledError):
                    raise llm_exc
                logger.warning(
                    "生成 Wiki 来源页失败（kb=%s source=%s）：%s",
                    knowledge_base_id,
                    src.id,
                    llm_exc,
                )
                stats.failed_pages += 1
                step_done += 1
                continue

            if llm_res is not None:
                page_title, page_summary, page_content, aliases = llm_res
            else:
                page_title = item["fb_title"]
                page_summary = item["fb_summary"]
                page_content = item["fb_content"]
                aliases = list(item["aliases"])

            _upsert_generated_page(
                session,
                knowledge_base_id=knowledge_base_id,
                slug=item["slug"],
                page_type="summary",
                title=page_title,
                summary=page_summary,
                content=page_content,
                aliases=aliases,
                folder_labels=["文档概览"],
                chunk_ids=[c.id for c in item["chunks"][:6]],
                entity_id_by_chunk=None,
                default_entity_id=None,
                target_status=target_status,
                refresh_stale_only=refresh_stale_only,
                stats=stats,
            )
            if commit_per_page:
                session.commit()
            step_done += 1

        # Pass 1B: 为高频/受影响实体生成词条（提前跳过 human_edited 与非 stale）
        if check_cancel_fn is not None:
            check_cancel_fn()
        pending_entities: list[dict[str, Any]] = []
        for ent_idx, ent in enumerate(selected_entities, start=1):
            ent_chunk_ids = chunk_ids_by_entity.get(ent.id, [])
            ent_chunks = [chunk_by_id[cid] for cid in ent_chunk_ids if cid in chunk_by_id]
            ent_rels = relations_by_entity.get(ent.id, [])
            ent_slug = slugify(ent.name)
            existing_ent_page = session.scalar(
                select(WikiPage).where(
                    WikiPage.knowledge_base_id == knowledge_base_id,
                    WikiPage.slug == ent_slug,
                )
            )
            if existing_ent_page is not None and existing_ent_page.human_edited:
                if existing_ent_page.status != "stale":
                    existing_ent_page.status = "stale"
                    session.flush()
                stats.skipped_human_edited += 1
                step_done += 1
                continue
            if (
                refresh_stale_only
                and existing_ent_page is not None
                and existing_ent_page.status != "stale"
            ):
                step_done += 1
                continue

            curated_ent_chunks = filter_informative_chunks(
                ent_chunks,
                get_text=lambda c: c.content or "",
                min_chars=30,
                dedupe=True,
            )
            fb_title, fb_summary, fb_content = _build_entity_fallback_markdown(
                ent, ent_rels, entity_name_by_id, curated_ent_chunks
            )
            rel_lines = "\n".join(
                f"- {entity_name_by_id.get(r.source_entity_id, '')} -[{r.relation_type}]-> "
                f"{entity_name_by_id.get(r.target_entity_id, '')}"
                for r in ent_rels[:8]
            )
            ev_lines = "\n".join(
                f"[证据 {idx}] {ch.content.strip()[:400]}"
                for idx, ch in enumerate(curated_ent_chunks[:5], start=1)
            )
            prompt = (
                f"请为知识概念/实体《{ent.name}》（类型：{ent.entity_type}）撰写维基词条"
                f"（granularity={resolved_granularity}）。\n"
                f"既有描述：{ent.description or '暂无'}\n"
                f"图谱关系：\n{rel_lines or '暂无'}\n"
                f"原文证据：\n{ev_lines or '暂无'}"
            )
            pending_entities.append(
                {
                    "idx": ent_idx,
                    "ent": ent,
                    "slug": ent_slug,
                    "chunk_ids": ent_chunk_ids,
                    "fb_title": fb_title,
                    "fb_summary": fb_summary,
                    "fb_content": fb_content,
                    "aliases": [],
                    "prompt": prompt,
                }
            )

        for pos, (item, llm_res, llm_exc) in enumerate(
            _iter_ordered_llm_results(
                pending_entities,
                llm=llm,
                concurrency=concurrency,
                build_prompt=lambda x: str(x["prompt"]),
                default_meta=lambda x: (
                    str(x["fb_title"]),
                    str(x["fb_summary"]),
                    list(x["aliases"]),
                ),
                language=language,
                check_cancel_fn=check_cancel_fn,
            ),
            start=1,
        ):
            ent = item["ent"]
            _emit(
                "wiki_entity",
                f"核心概念词条 ({item['idx']}/{len(selected_entities)})：{ent.name}",
                force=(pos == 1),
            )
            if llm_exc is not None:
                if isinstance(llm_exc, JobCancelledError):
                    raise llm_exc
                logger.warning(
                    "生成 Wiki 实体页失败（kb=%s entity=%s）：%s",
                    knowledge_base_id,
                    ent.name,
                    llm_exc,
                )
                stats.failed_pages += 1
                step_done += 1
                continue

            if llm_res is not None:
                page_title, page_summary, page_content, aliases = llm_res
            else:
                page_title = item["fb_title"]
                page_summary = item["fb_summary"]
                page_content = item["fb_content"]
                aliases = list(item["aliases"])

            folder_type = _infer_entity_folder_type(ent.name, ent.entity_type)
            ent_chunk_ids = item["chunk_ids"]
            entity_chunk_map = {cid: ent.id for cid in ent_chunk_ids[:8]}
            _upsert_generated_page(
                session,
                knowledge_base_id=knowledge_base_id,
                slug=item["slug"],
                page_type="entity" if ent.entity_type else "concept",
                title=page_title,
                summary=page_summary,
                content=page_content,
                aliases=aliases,
                folder_labels=["核心概念", folder_type],
                chunk_ids=ent_chunk_ids[:8],
                entity_id_by_chunk=entity_chunk_map,
                default_entity_id=ent.id,
                target_status=target_status,
                refresh_stale_only=refresh_stale_only,
                stats=stats,
            )
            if commit_per_page:
                session.commit()
            step_done += 1

        # Pass 2: 更新全库总览 index 页并重算双向内链
        if check_cancel_fn is not None:
            check_cancel_fn()
        _emit("wiki_linkify", "正在生成知识总览索引并重算双向内链…", force=True)
        all_pages = list(
            session.scalars(
                select(WikiPage)
                .where(
                    WikiPage.knowledge_base_id == knowledge_base_id,
                    WikiPage.slug != "kb-index",
                )
                .order_by(WikiPage.page_type.asc(), WikiPage.title.asc())
            ).all()
        )
        if all_pages:
            index_lines = [
                f"# {kb.name} 知识维基总览",
                "",
                (
                    f"本知识库当前共收录 {len(all_pages)} 个结构化维基词条，"
                    f"来源涵盖 {len(all_ready_source_ids)} 份已就绪文档。"
                ),
                "",
            ]
            grouped: dict[str, list[WikiPage]] = defaultdict(list)
            for p in all_pages:
                grouped[p.page_type].append(p)
            for ptype, items in grouped.items():
                index_lines.extend([f"## {ptype}", ""])
                for item in items:
                    desc = f" — {item.summary}" if item.summary else ""
                    index_lines.append(f"- [[{item.slug}]]（{item.title}）{desc}")
                index_lines.append("")

            _upsert_generated_page(
                session,
                knowledge_base_id=knowledge_base_id,
                slug="kb-index",
                page_type="index",
                title=f"{kb.name} 知识维基总览",
                summary=f"全库 {len(all_pages)} 个维基词条索引导航页。",
                content="\n".join(index_lines),
                aliases=["知识总览", "index"],
                folder_labels=["知识总览"],
                chunk_ids=[],
                entity_id_by_chunk=None,
                default_entity_id=None,
                target_status=target_status,
                refresh_stale_only=False,
                stats=stats,
            )

        stats.linked_pages = rebuild_kb_links(
            session, knowledge_base_id=knowledge_base_id, apply_linkify=True
        )
        session.flush()
        return stats
