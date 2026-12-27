"""WeKnora 单阶段（默认）与两阶段（兼容）知识图谱抽取及索引化增量维护。"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.app.core.ports import GraphStore
from backend.app.services.chunker import (
    filter_informative_chunks,
    is_low_info_chunk_text,
    strip_image_placeholders,
)
from backend.app.services.graph_rag.factory import get_graph_store
from backend.app.services.jobs import JobCancelledError
from backend.db.knowledge_models import KnowledgeChunk, KnowledgeSource

logger = logging.getLogger(__name__)

ENTITY_TYPES = frozenset({
    "Person",
    "Organization",
    "Location",
    "Product",
    "Event",
    "Date",
    "Work",
    "Concept",
    "Resource",
    "Category",
    "Operation",
})

# 默认单篇文档图谱抽取上限比例（整篇有效单元的 30%，均匀抽样覆盖全篇）
DEFAULT_GRAPH_CHUNK_RATIO = 0.30
DEFAULT_GRAPH_EXTRACTION_MODE = "single_stage"
DEFAULT_GRAPH_EXTRACTION_UNIT = "parent_mapped"
DEFAULT_GRAPH_EXTRACTION_CONCURRENCY = 4

WEKNORA_TAG_OPTIONS: tuple[str, ...] = (
    "Content",
    "Culture",
    "Person",
    "Event",
    "Time",
    "Location",
    "Work",
    "Author",
    "Relation",
    "Attribute",
)

WEKNORA_DEFAULT_TAGS: tuple[str, ...] = ("Author", "Alias")

WEKNORA_DEFAULT_EXTRACT_DESCRIPTION = (
    "Based on the given text, complete the information extraction task following these steps, "
    "ensuring clear logic and complete, accurate information:\n\n"
    "## Step 1: Entity Extraction and Attribute Enrichment\n"
    "1. **Extract core entities**: Read through the text and extract all core entities relevant "
    "to the task in logical order (such as narrative order or entity association closeness).\n"
    "2. **Enrich entity attributes**: For each extracted entity, comprehensively supplement its "
    "detailed attributes explicitly mentioned in the text, ensuring no key attributes "
    "are omitted.\n\n"
    "## Step 2: Relationship Extraction and Verification\n"
    "1. **Identify relationship types**: Select corresponding types only from the specified "
    "relationship list. Allowed relationship types are: %s.\n"
    "2. **Extract valid relationships**: Based on the extracted entities and attributes, identify "
    "relationships that genuinely exist in the text, ensuring relationships are factually accurate "
    "with no false associations.\n"
    "3. **Clarify relationship subjects**: For each extracted relationship, clearly annotate the "
    "two associated entities to avoid subject confusion.\n"
    "4. **Supplement related attributes**: If the text contains supplementary information directly "
    "related to a relationship, include it as a related attribute of the relationship.\n\n"
    "Output ONLY a JSON array containing entity objects "
    '({"entity": "...", "entity_attributes": ["..."]}) and relation objects '
    '({"entity1": "...", "entity2": "...", "relation": "..."}).'
)

WEKNORA_DEFAULT_EXAMPLES: tuple[dict[str, Any], ...] = (
    {
        "text": (
            '"Romeo and Juliet" is a tragedy written by William Shakespeare early in his career '
            "about the romance between two Italian youths from feuding families.\n"
            "It was among Shakespeare's most popular plays during his lifetime. The play is also "
            'known by its alternative title "The Most Excellent and Lamentable Tragedy of Romeo '
            'and Juliet".\n'
            "The story follows Romeo of the Montague family and Juliet of the Capulet family, "
            "whose forbidden love ends in tragedy."
        ),
        "nodes": [
            {
                "name": "Romeo and Juliet",
                "attributes": [
                    "A tragedy by William Shakespeare",
                    "Also known as 'The Most Excellent and Lamentable Tragedy of Romeo and Juliet'",
                    "Among Shakespeare's most popular plays",
                ],
            },
            {
                "name": "The Most Excellent and Lamentable Tragedy of Romeo and Juliet",
                "attributes": ["Alternative title for Romeo and Juliet"],
            },
            {
                "name": "William Shakespeare",
                "attributes": [
                    "Playwright",
                    "Author of Romeo and Juliet, written early in his career",
                ],
            },
        ],
        "relations": [
            {
                "node1": "Romeo and Juliet",
                "node2": "William Shakespeare",
                "type": "Author",
            },
            {
                "node1": "Romeo and Juliet",
                "node2": "The Most Excellent and Lamentable Tragedy of Romeo and Juliet",
                "type": "Alias",
            },
        ],
    },
)

WEKNORA_FABRI_TEXT_WITH_TAG = (
    "Please randomly generate a text related to %s, with a word count between [50-200], "
    "and try to include some professional terms or typical elements related to these tags "
    "to make the text more targeted and relevant."
)
WEKNORA_FABRI_TEXT_NO_TAG = (
    "Please randomly generate a text with freely chosen content, "
    "with a word count between [50-200]."
)


class ModelDeclinedError(ValueError):
    """LLM 返回纯自然语言拒答（如目录/纯图片块），重试不会改善，直接跳过。"""


@dataclass(frozen=True)
class ExtractConfig:
    """对齐 WeKnora ExtractConfig 的知识库级图谱抽取配置。"""

    enabled: bool = False
    extraction_mode: str = DEFAULT_GRAPH_EXTRACTION_MODE
    tags: list[str] = field(default_factory=lambda: list(WEKNORA_DEFAULT_TAGS))
    text: str = ""
    nodes: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    custom_instructions: str = ""


def parse_extract_config(
    raw_cfg: dict[str, Any] | None,
    *,
    default_enabled: bool = False,
    default_mode: str = DEFAULT_GRAPH_EXTRACTION_MODE,
) -> ExtractConfig:
    """从 KnowledgeBase.retrieval_config 解析 WeKnora ExtractConfig（兼容旧字段）。"""
    cfg = dict(raw_cfg or {})
    mode = str(cfg.get("extraction_mode") or default_mode or DEFAULT_GRAPH_EXTRACTION_MODE).strip()
    if mode not in {"single_stage", "two_stage"}:
        mode = DEFAULT_GRAPH_EXTRACTION_MODE

    raw_tags = cfg.get("tags")
    if isinstance(raw_tags, list):
        tags = [str(t).strip()[:64] for t in raw_tags if str(t).strip()]
    else:
        tags = list(WEKNORA_DEFAULT_TAGS)

    raw_nodes = cfg.get("nodes")
    nodes: list[dict[str, Any]] = []
    if isinstance(raw_nodes, list):
        for n in raw_nodes:
            if not isinstance(n, dict):
                continue
            name = str(n.get("name") or n.get("title") or n.get("entity") or "").strip()
            if not name:
                continue
            attrs_raw = n.get("attributes") or n.get("entity_attributes") or []
            attrs = (
                [str(a).strip() for a in attrs_raw if str(a).strip()]
                if isinstance(attrs_raw, list)
                else []
            )
            nodes.append({"name": name, "attributes": attrs})

    raw_rels = cfg.get("relations")
    relations: list[dict[str, Any]] = []
    if isinstance(raw_rels, list):
        for r in raw_rels:
            if not isinstance(r, dict):
                continue
            n1 = str(r.get("node1") or r.get("source") or r.get("entity1") or "").strip()
            n2 = str(r.get("node2") or r.get("target") or r.get("entity2") or "").strip()
            rtype = str(r.get("type") or r.get("relation") or "").strip()
            if n1 and n2 and rtype:
                relations.append({"node1": n1, "node2": n2, "type": rtype})

    return ExtractConfig(
        enabled=bool(cfg.get("graph_enabled", default_enabled)),
        extraction_mode=mode,
        tags=tags,
        text=str(cfg.get("text") or "").strip()[:5000],
        nodes=nodes,
        relations=relations,
        custom_instructions=str(cfg.get("custom_instructions") or "").strip()[:4000],
    )


def _format_weknora_extraction_example(
    nodes: Sequence[dict[str, Any]],
    relations: Sequence[dict[str, Any]],
) -> str:
    items: list[dict[str, Any]] = []
    for node in nodes:
        name = str(node.get("name") or node.get("title") or "").strip()
        if not name:
            continue
        item: dict[str, Any] = {"entity": name}
        attrs = node.get("attributes") or []
        if isinstance(attrs, list) and attrs:
            item["entity_attributes"] = [str(a).strip() for a in attrs if str(a).strip()]
        items.append(item)
    for rel in relations:
        n1 = str(rel.get("node1") or rel.get("source") or "").strip()
        n2 = str(rel.get("node2") or rel.get("target") or "").strip()
        rtype = str(rel.get("type") or rel.get("relation") or "").strip()
        if n1 and n2 and rtype:
            items.append({"entity1": n1, "entity2": n2, "relation": rtype})
    return "```json\n" + json.dumps(items, ensure_ascii=False, indent=2) + "\n```"


def build_weknora_graph_messages(
    content: str,
    config: ExtractConfig | None = None,
) -> list[dict[str, str]]:
    """对齐 WeKnora QAPromptGenerator.Render 生成单阶段系统/用户消息。"""
    cfg = config or ExtractConfig()
    tags = cfg.tags
    if tags:
        tags_json = json.dumps(tags, ensure_ascii=False)
        description = WEKNORA_DEFAULT_EXTRACT_DESCRIPTION % tags_json
    else:
        description = WEKNORA_DEFAULT_EXTRACT_DESCRIPTION % "any concise explicit relation type"

    sys_lines = [description]
    if cfg.custom_instructions:
        sys_lines.append(
            f"\n## Additional Domain Instructions\n{cfg.custom_instructions}\n"
            "(Follow the JSON output protocol defined above.)"
        )

    examples: list[dict[str, Any]] = []
    if cfg.text and (cfg.nodes or cfg.relations):
        examples.append({"text": cfg.text, "nodes": cfg.nodes, "relations": cfg.relations})
    else:
        examples.extend(WEKNORA_DEFAULT_EXAMPLES)

    if examples:
        sys_lines.append("# Examples")
        for ex in examples:
            sys_lines.append(f"Q: {str(ex['text']).strip()}")
            sys_lines.append(
                "A: "
                + _format_weknora_extraction_example(
                    ex.get("nodes") or [], ex.get("relations") or []
                )
            )
            sys_lines.append("")

    user_prompt = f"# Question\nQ: {content}\nA: "
    return [
        {"role": "system", "content": "\n".join(sys_lines)},
        {"role": "user", "content": user_prompt},
    ]


_NOISE_ESCAPE_RE = re.compile(r"^\\[nrtbfv0\"'\\]+$")
_NOISE_PRINTF_RE = re.compile(r"^%[-+ #0]*\d*(?:\.\d+)?[cdifosuxXp]$")
_NOISE_PUNCT_RE = re.compile(r"^[\W_]+$", re.UNICODE)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_XML_IMAGE_RE = re.compile(r"<image[^>]*>.*?</image>", re.IGNORECASE | re.DOTALL)


def is_noise_entity_name(name: str) -> bool:
    """过滤 LLM 误抽出的控制转义符、printf 占位符或纯符号噪声节点。"""
    cleaned = (name or "").strip()
    if not cleaned:
        return True
    if _NOISE_ESCAPE_RE.match(cleaned) or _NOISE_PRINTF_RE.match(cleaned):
        return True
    if len(cleaned) <= 1 and not re.match(r"[\u4e00-\u9fffA-Za-z0-9]", cleaned):
        return True
    return bool(_NOISE_PUNCT_RE.match(cleaned))


def _chunk_has_extractable_text(content: str) -> bool:
    """对齐 WeKnora chunkHasExtractableText：跳过只含图片占位符或空文本的切片。"""
    stripped = _XML_IMAGE_RE.sub("", _MD_IMAGE_RE.sub("", content or "")).strip()
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z0-9]", stripped))


@dataclass(frozen=True)
class GraphExtractionUnit:
    """图谱抽取请求单元：parent_mapped 模式下聚合父块文本并保留下属子块供证据回填。"""

    unit_id: str
    content: str
    child_chunks: tuple[KnowledgeChunk, ...]
    fallback_chunk_id: str
    sequence: int


def select_graph_chunks(chunks: Sequence[KnowledgeChunk]) -> list[KnowledgeChunk]:
    """筛选含可抽取正文的有效切片（剔除纯图占位 / 目录 / 极短碎片 / 重复文本块）。"""
    extractable = [c for c in chunks if _chunk_has_extractable_text(c.content or "")]
    return filter_informative_chunks(
        extractable,
        get_text=lambda c: c.content or "",
        min_chars=30,
        dedupe=True,
    )


def build_graph_extraction_units(
    chunks: Sequence[KnowledgeChunk],
    *,
    extraction_unit: str = DEFAULT_GRAPH_EXTRACTION_UNIT,
) -> list[GraphExtractionUnit]:
    """将文档切片组织为抽取单元；parent_mapped 优先按父块抽取并保留子块映射，无父块自动回退子块。"""
    ordered = sorted(chunks, key=lambda c: (int(c.sequence or 0), str(c.id or "")))
    mode = (extraction_unit or DEFAULT_GRAPH_EXTRACTION_UNIT).strip().lower()
    if mode not in {"parent_mapped", "child"}:
        mode = DEFAULT_GRAPH_EXTRACTION_UNIT

    if mode == "child":
        non_parents = select_graph_chunks(
            [c for c in ordered if (c.chunk_role or "") != "parent"]
        )
        return [
            GraphExtractionUnit(
                unit_id=c.id,
                content=c.content or "",
                child_chunks=(c,),
                fallback_chunk_id=c.id,
                sequence=int(c.sequence or 0),
            )
            for c in non_parents
        ]

    parents = [c for c in ordered if (c.chunk_role or "") == "parent"]
    parent_ids = {p.id for p in parents}
    children_by_parent: dict[str, list[KnowledgeChunk]] = {}
    orphan_children: list[KnowledgeChunk] = []

    for c in ordered:
        if (c.chunk_role or "") == "parent":
            continue
        if not _chunk_has_extractable_text(c.content or ""):
            continue
        if c.parent_id and c.parent_id in parent_ids:
            children_by_parent.setdefault(c.parent_id, []).append(c)
        else:
            orphan_children.append(c)

    units: list[GraphExtractionUnit] = []
    for p in parents:
        kids = children_by_parent.get(p.id)
        if not kids:
            continue
        p_content = p.content or ""
        unit_text = (
            p_content
            if _chunk_has_extractable_text(p_content)
            else "\n\n".join(k.content or "" for k in kids)
        )
        units.append(
            GraphExtractionUnit(
                unit_id=p.id,
                content=unit_text,
                child_chunks=tuple(kids),
                fallback_chunk_id=kids[0].id,
                sequence=int(p.sequence or 0),
            )
        )

    for c in orphan_children:
        units.append(
            GraphExtractionUnit(
                unit_id=c.id,
                content=c.content or "",
                child_chunks=(c,),
                fallback_chunk_id=c.id,
                sequence=int(c.sequence or 0),
            )
        )

    units.sort(key=lambda u: (u.sequence, u.unit_id))
    # 过滤目录、极短碎片及去重后的重复块，保留高质量单元参与后续均匀抽样；全部过滤则保底回退
    filtered_units: list[GraphExtractionUnit] = []
    seen_texts: set[str] = set()
    for u in units:
        if is_low_info_chunk_text(u.content, min_chars=30):
            continue
        norm = re.sub(r"\s+", " ", strip_image_placeholders(u.content)).strip().lower()
        if norm in seen_texts:
            continue
        seen_texts.add(norm)
        filtered_units.append(u)
    return filtered_units if filtered_units else units


_COMPACT_WS_RE = re.compile(r"\s+")


def _compact_match_text(text: str) -> str:
    return _COMPACT_WS_RE.sub("", text or "").casefold()


def map_graph_items_to_children(
    unit: GraphExtractionUnit,
    nodes: Sequence[Mapping[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]]:
    """将父块抽取的实体/关系按原文精确回填至对应子块 chunk_id，避免跨子块边丢失与证据变粗。"""
    if not nodes:
        return []
    if len(unit.child_chunks) == 1:
        return [
            (
                unit.child_chunks[0].id,
                [dict(n) for n in nodes],
                [dict(r) for r in relations],
            )
        ]

    child_ids = [c.id for c in unit.child_chunks]
    child_raw_cf = {c.id: (c.content or "").casefold() for c in unit.child_chunks}
    child_compact_cf = {c.id: _compact_match_text(c.content or "") for c in unit.child_chunks}

    child_nodes: dict[str, dict[str, dict[str, Any]]] = {cid: {} for cid in child_ids}
    child_rels: dict[str, list[dict[str, Any]]] = {cid: [] for cid in child_ids}
    node_by_key: dict[str, dict[str, Any]] = {}
    hits_by_key: dict[str, list[str]] = {}

    for raw_node in nodes:
        node = dict(raw_node)
        name = str(node.get("title") or node.get("name") or "").strip()
        if not name:
            continue
        key = name.casefold()
        node_by_key[key] = node
        compact_name = _compact_match_text(name)

        matched = [cid for cid in child_ids if key in child_raw_cf[cid]]
        if not matched and compact_name:
            matched = [cid for cid in child_ids if compact_name in child_compact_cf[cid]]
        if not matched:
            matched = [unit.fallback_chunk_id]

        hits_by_key[key] = matched
        for cid in matched:
            child_nodes[cid].setdefault(key, node)

    for raw_rel in relations:
        rel = dict(raw_rel)
        src_name = str(rel.get("source") or rel.get("node1") or "").strip()
        dst_name = str(rel.get("target") or rel.get("node2") or "").strip()
        src_key = src_name.casefold()
        dst_key = dst_name.casefold()
        src_hits = hits_by_key.get(src_key, [])
        dst_hits = hits_by_key.get(dst_key, [])
        src_set = set(src_hits)
        dst_set = set(dst_hits)

        both = [cid for cid in child_ids if cid in src_set and cid in dst_set]
        if both:
            targets = both
        elif src_hits:
            targets = [src_hits[0]]
        elif dst_hits:
            targets = [dst_hits[0]]
        else:
            targets = [unit.fallback_chunk_id]

        for cid in targets:
            child_rels[cid].append(rel)
            # 确保跨子块关系的两个端点同时出现在该子块调用内，防止 GraphStore 静默丢边
            if src_key in node_by_key:
                child_nodes[cid].setdefault(src_key, node_by_key[src_key])
            if dst_key in node_by_key:
                child_nodes[cid].setdefault(dst_key, node_by_key[dst_key])

    return [
        (cid, list(child_nodes[cid].values()), child_rels[cid])
        for cid in child_ids
        if child_nodes[cid]
    ]


def _model_stopped_on_its_own(finish_reason: str | None) -> bool:
    if finish_reason is None:
        return True
    r = finish_reason.strip().lower()
    if not r:
        return True
    return r not in {"length", "max_tokens", "incomplete"}


def parse_weknora_graph_json(
    raw: str,
    *,
    finish_reason: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """对齐 WeKnora Formater.ParseGraph 解析单阶段混合 JSON 数组并合并重复实体属性。"""
    cleaned_raw = _THINK_BLOCK_RE.sub("", raw or "").strip()
    if not cleaned_raw:
        raise ValueError("empty LLM graph output")

    try:
        parsed = _load_json_array(cleaned_raw)
    except json.JSONDecodeError as exc:
        if "{" not in cleaned_raw and "[" not in cleaned_raw:
            if _model_stopped_on_its_own(finish_reason):
                preview = cleaned_raw[:120] + ("…" if len(cleaned_raw) > 120 else "")
                raise ModelDeclinedError(
                    f"model output is prose, not extractable structured content: {preview}"
                ) from exc
            raise ValueError(
                f"graph extraction stopped before JSON (finish_reason={finish_reason!r})"
            ) from exc
        raise ValueError(f"failed to parse JSON content: {exc}") from exc

    if isinstance(parsed, dict):
        items: list[Any] = [parsed]
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ValueError(f"expected list or dict, got {type(parsed).__name__}")

    nodes_by_key: dict[str, dict[str, Any]] = {}
    relations_raw: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        ent_name = item.get("entity") or item.get("name") or item.get("title")
        src_name = item.get("entity1") or item.get("source") or item.get("node1")
        dst_name = item.get("entity2") or item.get("target") or item.get("node2")
        rel_val = item.get("relation") or item.get("type") or item.get("description")

        if ent_name is not None and str(ent_name).strip():
            name = str(ent_name).strip()[:200]
            if is_noise_entity_name(name):
                continue
            attrs_raw = item.get("entity_attributes") or item.get("attributes") or []
            attrs = (
                [str(a).strip()[:500] for a in attrs_raw if str(a).strip()]
                if isinstance(attrs_raw, list)
                else ([str(attrs_raw).strip()[:500]] if str(attrs_raw).strip() else [])
            )
            etype = str(item.get("entity_type") or item.get("type") or "Concept").strip()[:64]
            key = name.casefold()
            if key in nodes_by_key:
                existing_attrs = nodes_by_key[key]["attributes"]
                seen_a = {a.casefold() for a in existing_attrs}
                for a in attrs:
                    if a.casefold() not in seen_a:
                        seen_a.add(a.casefold())
                        existing_attrs.append(a)
            else:
                nodes_by_key[key] = {
                    "name": name,
                    "title": name,
                    "entity_type": etype or "Concept",
                    "attributes": attrs,
                    "description": "; ".join(attrs)[:1000],
                }
        elif src_name is not None and dst_name is not None and rel_val is not None:
            s_clean = str(src_name).strip()[:200]
            t_clean = str(dst_name).strip()[:200]
            r_clean = str(rel_val).strip()[:120]
            if (
                not s_clean
                or not t_clean
                or not r_clean
                or s_clean.casefold() == t_clean.casefold()
                or is_noise_entity_name(s_clean)
                or is_noise_entity_name(t_clean)
            ):
                continue
            try:
                strength = max(1.0, min(10.0, float(item.get("strength", 6.0))))
            except (TypeError, ValueError):
                strength = 6.0
            relations_raw.append(
                {
                    "source": s_clean,
                    "target": t_clean,
                    "node1": s_clean,
                    "node2": t_clean,
                    "relation": r_clean,
                    "relation_type": r_clean,
                    "type": r_clean,
                    "strength": strength,
                }
            )

    # 若关系端点尚未出现在 nodes 中，补齐最小节点定义，避免丢边
    for rel in relations_raw:
        for nm in (rel["source"], rel["target"]):
            key = nm.casefold()
            if key not in nodes_by_key:
                nodes_by_key[key] = {
                    "name": nm,
                    "title": nm,
                    "entity_type": "Concept",
                    "attributes": [],
                    "description": "",
                }

    return list(nodes_by_key.values()), relations_raw


@dataclass(frozen=True)
class Triple:
    subject: str
    predicate: str
    object: str
    subject_type: str = "Concept"
    object_type: str = "Concept"


@dataclass(frozen=True)
class ExtractedEntity:
    title: str
    entity_type: str
    description: str


@dataclass(frozen=True)
class ExtractedRelation:
    source: str
    target: str
    description: str
    strength: float


TRIPLE_PROMPT = (
    "从以下文档片段中抽取关键实体关系三元组，仅返回 JSON 数组，"
    "每项包含 subject, predicate, object, subject_type, object_type 字段：\n\n{content}"
)

ENTITY_EXTRACT_PROMPT = (
    "Extract all entities from the text using ONLY EntityTypes: "
    "[{entity_types}].\n"
    "Output ONLY a JSON array of objects with fields: title, type, description.\n\n{content}"
)

RELATION_EXTRACT_PROMPT = (
    "Given the extracted entities {entities_json} and the source text below, "
    "extract explicit relationships between those entities.\n"
    "Output ONLY a JSON array of objects with fields: source, target, description, "
    "strength (integer 1-10).\n\n{content}"
)


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _strip_code_fence(raw: str) -> str:
    text = _THINK_BLOCK_RE.sub("", raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    return text


def _load_json_array(raw: str) -> object:
    """容错解析 LLM 返回的 JSON 数组：兼容 <think>、前后说明文本与 Markdown 代码块。"""
    cleaned = _strip_code_fence(raw)
    if not cleaned:
        raise ValueError("empty LLM graph output")
    try:
        return json.loads(cleaned, strict=False)
    except json.JSONDecodeError:
        pass

    for match in _FENCED_BLOCK_RE.finditer(_THINK_BLOCK_RE.sub("", raw or "")):
        candidate = match.group(1).strip()
        if candidate:
            try:
                return json.loads(candidate, strict=False)
            except json.JSONDecodeError:
                continue

    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end > start:
        return json.loads(cleaned[start : end + 1], strict=False)
    return json.loads(cleaned, strict=False)


def parse_triples_json(raw: str) -> list[Triple]:
    """宽容解析 JSON 数组为已校验的 Triple 对象列表。"""
    data = _load_json_array(raw)
    if not isinstance(data, list):
        raise ValueError("triple extraction output must be a JSON array")
    triples: list[Triple] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        subj = str(item.get("subject", "")).strip()
        pred = str(item.get("predicate", "")).strip()
        obj = str(item.get("object", "")).strip()
        if not subj or not pred or not obj:
            continue
        triples.append(
            Triple(
                subject=subj[:200],
                predicate=pred[:120],
                object=obj[:200],
                subject_type=str(item.get("subject_type", "Concept")).strip()[:64] or "Concept",
                object_type=str(item.get("object_type", "Concept")).strip()[:64] or "Concept",
            )
        )
    return triples


def parse_entities_json(
    raw: str, *, allowed_types: Sequence[str] | frozenset[str] = ENTITY_TYPES
) -> list[ExtractedEntity]:
    """解析 WeKnora 实体抽取 JSON 数组，并强制校验规范的 EntityType。"""
    data = _load_json_array(raw)
    if not isinstance(data, list):
        raise ValueError("entity extraction output must be a JSON array")
    type_set = frozenset(allowed_types) or ENTITY_TYPES
    entities: list[ExtractedEntity] = []
    seen_lower: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()[:200]
        etype = str(item.get("type", "")).strip()
        key = title.casefold()
        # MySQL 默认 utf8mb4_0900_ai_ci 大小写不敏感，按 casefold 去重避免 1062 唯一键冲突
        if not title or is_noise_entity_name(title) or etype not in type_set or key in seen_lower:
            continue
        seen_lower.add(key)
        desc = str(item.get("description", "")).strip()
        entities.append(ExtractedEntity(title=title, entity_type=etype, description=desc))
    return entities


def parse_relations_json(
    raw: str, *, valid_titles: set[str]
) -> list[ExtractedRelation]:
    """解析 WeKnora 关系抽取 JSON 数组，仅保留指向已知实体的关系。"""
    data = _load_json_array(raw)
    if not isinstance(data, list):
        raise ValueError("relationship extraction output must be a JSON array")
    title_map = {t.casefold(): t for t in valid_titles}
    relations: list[ExtractedRelation] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        src_raw = str(item.get("source", "")).strip()
        dst_raw = str(item.get("target", "")).strip()
        desc = str(item.get("description", "")).strip()[:120]
        if not src_raw or not dst_raw or not desc:
            continue
        src = title_map.get(src_raw.casefold())
        dst = title_map.get(dst_raw.casefold())
        if src is None or dst is None or src == dst:
            continue
        raw_strength = item.get("strength", 5.0)
        try:
            strength = max(1.0, min(10.0, float(raw_strength)))
        except (TypeError, ValueError):
            strength = 5.0
        relations.append(
            ExtractedRelation(source=src, target=dst, description=desc, strength=strength)
        )
    return relations


def _resolve_chunk_source_id(
    session: Session, chunk_id: str, explicit_source_id: str | None
) -> str:
    if explicit_source_id and explicit_source_id.strip():
        return explicit_source_id
    found = session.scalar(select(KnowledgeChunk.source_id).where(KnowledgeChunk.id == chunk_id))
    return str(found or chunk_id)


def extract_and_store_triples(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> list[Triple]:
    """单次调用三元组抽取（兼容包装），写入带索引的 GraphStore 证据。"""
    if not content.strip():
        return []
    raw = invoke_fn(TRIPLE_PROMPT.format(content=content))
    triples = parse_triples_json(raw)
    if not triples:
        return []

    resolved_source_id = _resolve_chunk_source_id(session, chunk_id, source_id)
    store: GraphStore = graph_store or get_graph_store(session)
    entity_rows: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for t in triples:
        if t.subject not in seen_names:
            seen_names.add(t.subject)
            entity_rows.append({"title": t.subject, "type": t.subject_type, "description": ""})
        if t.object not in seen_names:
            seen_names.add(t.object)
            entity_rows.append({"title": t.object, "type": t.object_type, "description": ""})
    relation_rows = [
        {"source": t.subject, "target": t.object, "relation_type": t.predicate, "weight": 1.0}
        for t in triples
    ]
    store.save_chunk_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=resolved_source_id,
        chunk_id=chunk_id,
        entities=entity_rows,
        relations=relation_rows,
    )
    return triples


def _invoke_messages_compat(
    messages: list[dict[str, str]],
    *,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
) -> tuple[str, str | None]:
    if invoke_messages_fn is not None:
        return invoke_messages_fn(messages)
    combined = "\n\n".join(m["content"] for m in messages if m.get("content"))
    return invoke_fn(combined), None


def _call_single_stage_llm(
    content: str,
    *,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    extract_config: ExtractConfig | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """纯 LLM 调用与 JSON 解析（无 Session/DB 访问，可安全放入线程池并发）。"""
    if not _chunk_has_extractable_text(content):
        return [], []
    messages = build_weknora_graph_messages(content, extract_config)
    raw, finish_reason = _invoke_messages_compat(
        messages,
        invoke_fn=invoke_fn,
        invoke_messages_fn=invoke_messages_fn,
    )
    return parse_weknora_graph_json(raw, finish_reason=finish_reason)


def _call_two_stage_llm(
    content: str,
    *,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """两阶段纯 LLM 调用与 JSON 解析（无 Session/DB 访问，可安全放入线程池并发）。"""
    if not content.strip():
        return [], []
    allowed = tuple(t for t in (entity_types or ()) if t in ENTITY_TYPES) or tuple(
        sorted(ENTITY_TYPES)
    )
    entities = parse_entities_json(
        invoke_fn(
            ENTITY_EXTRACT_PROMPT.format(
                entity_types=", ".join(allowed),
                content=content,
            )
        ),
        allowed_types=allowed,
    )
    if not entities:
        return [], []
    relations: list[ExtractedRelation] = []
    if len(entities) >= 2:
        entities_json = json.dumps(
            [{"title": e.title, "type": e.entity_type} for e in entities],
            ensure_ascii=False,
        )
        relations = parse_relations_json(
            invoke_fn(
                RELATION_EXTRACT_PROMPT.format(
                    entities_json=entities_json, content=content
                )
            ),
            valid_titles={e.title for e in entities},
        )
    node_dicts = [
        {
            "name": e.title,
            "title": e.title,
            "entity_type": e.entity_type,
            "description": e.description,
        }
        for e in entities
    ]
    rel_dicts = [
        {
            "source": r.source,
            "target": r.target,
            "description": r.description,
            "strength": r.strength,
        }
        for r in relations
    ]
    return node_dicts, rel_dicts


def extract_graph_single_stage(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    extract_config: ExtractConfig | None = None,
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """WeKnora 单阶段抽取：一次 LLM 调用返回实体+属性+关系并写入 GraphStore。"""
    nodes, relations = _call_single_stage_llm(
        content,
        invoke_fn=invoke_fn,
        invoke_messages_fn=invoke_messages_fn,
        extract_config=extract_config,
    )
    if not nodes:
        return [], []
    resolved_source_id = _resolve_chunk_source_id(session, chunk_id, source_id)
    store: GraphStore = graph_store or get_graph_store(session)
    store.save_chunk_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=resolved_source_id,
        chunk_id=chunk_id,
        entities=nodes,
        relations=relations,
    )
    return nodes, relations


def extract_text_relations_preview(
    *,
    text: str,
    tags: Sequence[str],
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    custom_instructions: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """对齐 WeKnora ExtractTextRelations：按标签试提取示例文本中的节点与关系。"""
    clean_tags = [str(t).strip() for t in tags if str(t).strip()]
    cfg = ExtractConfig(
        enabled=True,
        extraction_mode="single_stage",
        tags=clean_tags,
        custom_instructions=custom_instructions,
    )
    messages = build_weknora_graph_messages(text, cfg)
    raw, finish_reason = _invoke_messages_compat(
        messages,
        invoke_fn=invoke_fn,
        invoke_messages_fn=invoke_messages_fn,
    )
    nodes, relations = parse_weknora_graph_json(raw, finish_reason=finish_reason)
    if clean_tags:
        allowed_lower = {t.casefold() for t in clean_tags}
        relations = [r for r in relations if r["relation"].casefold() in allowed_lower]
    return {
        "nodes": [
            {"name": n["name"], "attributes": list(n.get("attributes") or [])}
            for n in nodes
        ],
        "relations": [
            {"node1": r["node1"], "node2": r["node2"], "type": r["relation"]}
            for r in relations
        ],
    }


def extract_graph_two_stage(
    session: Session,
    *,
    knowledge_base_id: str,
    chunk_id: str,
    content: str,
    invoke_fn: Callable[[str], str],
    entity_types: Sequence[str] | None = None,
    source_id: str | None = None,
    graph_store: GraphStore | None = None,
) -> tuple[list[ExtractedEntity], list[ExtractedRelation]]:
    """两阶段图谱抽取：实体抽取 -> 约束关系抽取 -> 通过 GraphStore 写入证据与 PMI 权重。"""
    if not content.strip():
        return [], []

    allowed = tuple(t for t in (entity_types or ()) if t in ENTITY_TYPES) or tuple(
        sorted(ENTITY_TYPES)
    )
    entities = parse_entities_json(
        invoke_fn(
            ENTITY_EXTRACT_PROMPT.format(
                entity_types=", ".join(allowed),
                content=content,
            )
        ),
        allowed_types=allowed,
    )
    if not entities:
        return [], []

    relations: list[ExtractedRelation] = []
    if len(entities) >= 2:
        entities_json = json.dumps(
            [{"title": e.title, "type": e.entity_type} for e in entities],
            ensure_ascii=False,
        )
        relations = parse_relations_json(
            invoke_fn(
                RELATION_EXTRACT_PROMPT.format(
                    entities_json=entities_json, content=content
                )
            ),
            valid_titles={e.title for e in entities},
        )

    resolved_source_id = _resolve_chunk_source_id(session, chunk_id, source_id)
    store: GraphStore = graph_store or get_graph_store(session)
    store.save_chunk_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=resolved_source_id,
        chunk_id=chunk_id,
        entities=[
            {"title": e.title, "type": e.entity_type, "description": e.description}
            for e in entities
        ],
        relations=[
            {
                "source": r.source,
                "target": r.target,
                "description": r.description,
                "strength": r.strength,
            }
            for r in relations
        ],
    )
    return entities, relations


def compute_chunk_target_count(
    total_chunks: int,
    *,
    chunk_ratio: float | None = DEFAULT_GRAPH_CHUNK_RATIO,
    chunk_limit: int | None = None,
) -> int:
    """计算单篇文档图谱抽取的目标切片数：显式 limit 优先，否则按比例（默认 30%）向上取整。"""
    if total_chunks <= 0:
        return 0
    if chunk_limit is not None:
        return max(1, min(total_chunks, int(chunk_limit)))
    ratio = DEFAULT_GRAPH_CHUNK_RATIO if chunk_ratio is None else float(chunk_ratio)
    ratio = max(0.05, min(1.0, ratio))
    return max(1, min(total_chunks, math.ceil(total_chunks * ratio)))


def _sample_units_evenly(
    items: Sequence[Any], target_count: int
) -> list[Any]:
    """按顺序在整篇范围内均匀抽样，避免只抽到封面/目录。"""
    total = len(items)
    if total == 0 or target_count <= 0:
        return []
    if target_count >= total:
        return list(items)
    if target_count == 1:
        return [items[0]]
    chosen: list[Any] = []
    seen_indices: set[int] = set()
    for i in range(target_count):
        idx = round(i * (total - 1) / (target_count - 1))
        if idx not in seen_indices:
            seen_indices.add(idx)
            chosen.append(items[idx])
    return chosen


def _sample_chunks_evenly(
    chunks: Sequence[KnowledgeChunk], target_count: int
) -> list[KnowledgeChunk]:
    """按 sequence 顺序在整篇范围内均匀抽样，避免只抽到封面/目录。"""
    return _sample_units_evenly(chunks, target_count)


def preview_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    entity_types: Sequence[str] | None = None,
    sample_chunks: int = 3,
    chunk_ratio: float = DEFAULT_GRAPH_CHUNK_RATIO,
    extraction_mode: str = DEFAULT_GRAPH_EXTRACTION_MODE,
    extraction_unit: str = DEFAULT_GRAPH_EXTRACTION_UNIT,
    extract_config: ExtractConfig | None = None,
) -> dict[str, object]:
    """只读小样本测试构建：不写数据库、不清空现有图谱，供用户确认效果后再执行全量构建。"""
    src = session.get(KnowledgeSource, source_id)
    if src is None or src.knowledge_base_id != knowledge_base_id or src.status == "deleted":
        raise LookupError("来源文档不存在")

    raw_chunks = list(
        session.scalars(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.source_id == source_id)
            .order_by(KnowledgeChunk.sequence)
        ).all()
    )
    all_units = build_graph_extraction_units(raw_chunks, extraction_unit=extraction_unit)
    total_chunks = len(all_units)
    full_build_chunks = compute_chunk_target_count(total_chunks, chunk_ratio=chunk_ratio)
    sample_target = max(1, min(10, int(sample_chunks)))
    substantive = [u for u in all_units if len((u.content or "").strip()) >= 120]
    pool = substantive if len(substantive) >= min(sample_target, total_chunks) else all_units
    sampled: list[GraphExtractionUnit] = _sample_units_evenly(pool, min(sample_target, len(pool)))

    t0 = time.time()
    entities_by_key: dict[str, dict[str, Any]] = {}
    relations_out: list[dict[str, object]] = []
    processed = 0
    failed = 0
    declined = 0
    last_runtime_exc: Exception | None = None

    for unit in sampled:
        try:
            if extraction_mode == "two_stage":
                nodes, rels = _call_two_stage_llm(
                    unit.content,
                    invoke_fn=invoke_fn,
                    entity_types=entity_types,
                )
            else:
                nodes, rels = _call_single_stage_llm(
                    unit.content,
                    invoke_fn=invoke_fn,
                    invoke_messages_fn=invoke_messages_fn,
                    extract_config=extract_config,
                )
            for n in nodes:
                key = n["name"].casefold()
                if key not in entities_by_key:
                    entities_by_key[key] = {
                        "title": n["name"],
                        "name": n["name"],
                        "entity_type": n.get("entity_type", "Concept"),
                        "description": n.get("description", ""),
                        "attributes": list(n.get("attributes") or []),
                    }
            for r in rels:
                relations_out.append(
                    {
                        "source": r["source"],
                        "target": r["target"],
                        "description": r.get("relation") or r.get("description") or "",
                        "strength": r.get("strength", 6.0),
                    }
                )
            processed += 1
        except ModelDeclinedError as exc:
            declined += 1
            logger.info("图谱预览跳过模型拒答单元 %s：%s", unit.unit_id, exc)
        except (ValueError, json.JSONDecodeError, TypeError) as exc:
            failed += 1
            logger.warning("图谱预览跳过单元 %s（解析错误）：%s", unit.unit_id, exc)
        except Exception as exc:
            failed += 1
            last_runtime_exc = exc
            logger.warning("图谱预览跳过单元 %s（运行时错误）：%s", unit.unit_id, exc)

    if processed == 0 and failed > 0 and last_runtime_exc is not None:
        raise last_runtime_exc

    elapsed_sec = round(time.time() - t0, 2)
    avg_per_chunk = (elapsed_sec / processed) if processed > 0 else 0.0
    estimated_minutes = (
        round((avg_per_chunk * full_build_chunks) / 60.0, 1) if avg_per_chunk else None
    )
    return {
        "source_id": source_id,
        "filename": src.filename,
        "extraction_mode": extraction_mode,
        "extraction_unit": extraction_unit,
        "total_chunks": total_chunks,
        "chunk_ratio": max(0.05, min(1.0, float(chunk_ratio))),
        "full_build_chunks": full_build_chunks,
        "chunks_sampled": len(sampled),
        "chunks_processed": processed,
        "chunks_declined": declined,
        "chunks_failed": failed,
        "entities": list(entities_by_key.values()),
        "relations": relations_out,
        "elapsed_sec": elapsed_sec,
        "estimated_full_minutes": estimated_minutes,
    }


def _persist_unit_graph(
    session: Session,
    *,
    store: GraphStore,
    knowledge_base_id: str,
    source_id: str,
    unit: GraphExtractionUnit,
    nodes: Sequence[Mapping[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> None:
    if not nodes:
        return
    mapped = map_graph_items_to_children(unit, nodes, relations)
    for child_id, child_nodes, child_rels in mapped:
        store.save_chunk_graph(
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            chunk_id=child_id,
            entities=child_nodes,
            relations=child_rels,
        )


def _graph_checkpoint_path(checkpoint_dir: Path, knowledge_base_id: str, source_id: str) -> Path:
    return checkpoint_dir / knowledge_base_id / f"{source_id}.json"


def _load_graph_checkpoint(
    checkpoint_dir: Path | None,
    *,
    knowledge_base_id: str,
    source_id: str,
    chunk_ratio: float | None,
    chunk_limit: int | None,
    extraction_unit: str,
) -> tuple[set[str], set[str], int, int]:
    """读取匹配的图谱抽取分块检查点；参数变更或损坏时忽略并返回空状态。"""
    if checkpoint_dir is None:
        return set(), set(), 0, 0
    path = _graph_checkpoint_path(checkpoint_dir, knowledge_base_id, source_id)
    if not path.is_file():
        return set(), set(), 0, 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            return set(), set(), 0, 0
        expected_ratio = None if chunk_ratio is None else round(float(chunk_ratio), 4)
        if (
            data.get("extraction_unit") != extraction_unit
            or data.get("chunk_ratio") != expected_ratio
            or data.get("chunk_limit") != chunk_limit
        ):
            logger.info(
                "忽略过期的图谱断点 source=%s（配置已变更）", source_id
            )
            return set(), set(), 0, 0
        done_ids = {str(x) for x in (data.get("done_unit_ids") or []) if x}
        declined_ids = {str(x) for x in (data.get("declined_unit_ids") or []) if x}
        return (
            done_ids,
            declined_ids,
            int(data.get("entities_extracted") or 0),
            int(data.get("relations_extracted") or 0),
        )
    except Exception as exc:
        logger.warning("读取图谱断点失败 %s：%s", path, exc)
        return set(), set(), 0, 0


def _save_graph_checkpoint(
    checkpoint_dir: Path | None,
    *,
    knowledge_base_id: str,
    source_id: str,
    chunk_ratio: float | None,
    chunk_limit: int | None,
    extraction_unit: str,
    done_unit_ids: set[str],
    declined_unit_ids: set[str],
    entities_extracted: int,
    relations_extracted: int,
) -> None:
    """原子写入单文档分块级图谱抽取检查点（tmp + os.replace）。"""
    if checkpoint_dir is None:
        return
    path = _graph_checkpoint_path(checkpoint_dir, knowledge_base_id, source_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "extraction_unit": extraction_unit,
            "chunk_ratio": None if chunk_ratio is None else round(float(chunk_ratio), 4),
            "chunk_limit": chunk_limit,
            "done_unit_ids": sorted(done_unit_ids),
            "declined_unit_ids": sorted(declined_unit_ids),
            "entities_extracted": int(entities_extracted),
            "relations_extracted": int(relations_extracted),
        }
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        logger.warning("保存图谱断点失败 %s：%s", path, exc)


def _clear_graph_checkpoint(
    checkpoint_dir: Path | None,
    *,
    knowledge_base_id: str,
    source_id: str,
) -> None:
    if checkpoint_dir is None:
        return
    path = _graph_checkpoint_path(checkpoint_dir, knowledge_base_id, source_id)
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def extract_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    entity_types: Sequence[str] | None = None,
    chunk_limit: int | None = None,
    chunk_ratio: float | None = DEFAULT_GRAPH_CHUNK_RATIO,
    extraction_mode: str = DEFAULT_GRAPH_EXTRACTION_MODE,
    extraction_unit: str = DEFAULT_GRAPH_EXTRACTION_UNIT,
    concurrency: int = 1,
    extract_config: ExtractConfig | None = None,
    graph_store: GraphStore | None = None,
    on_progress: Callable[[int, int, int, int, int], None] | None = None,
    check_cancel_fn: Callable[[], None] | None = None,
    resume: bool = False,
    checkpoint_dir: Path | None = None,
    checkpoint_interval: int = 5,
) -> dict[str, int]:
    """对单文档按比例均匀抽样执行图谱抽取：支持并发、按序写库及分块级断点续传。"""
    store: GraphStore = graph_store or get_graph_store(session)
    done_unit_ids: set[str] = set()
    declined_unit_ids: set[str] = set()
    prior_entities = 0
    prior_relations = 0

    if resume and checkpoint_dir is not None:
        done_unit_ids, declined_unit_ids, prior_entities, prior_relations = (
            _load_graph_checkpoint(
                checkpoint_dir,
                knowledge_base_id=knowledge_base_id,
                source_id=source_id,
                chunk_ratio=chunk_ratio,
                chunk_limit=chunk_limit,
                extraction_unit=extraction_unit,
            )
        )
    if not resume or (checkpoint_dir is not None and not done_unit_ids and not declined_unit_ids):
        store.delete_source_graph(knowledge_base_id=knowledge_base_id, source_id=source_id)
        _clear_graph_checkpoint(
            checkpoint_dir, knowledge_base_id=knowledge_base_id, source_id=source_id
        )
        done_unit_ids = set()
        declined_unit_ids = set()
        prior_entities = 0
        prior_relations = 0

    raw_chunks = list(
        session.scalars(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.source_id == source_id)
            .order_by(KnowledgeChunk.sequence)
        ).all()
    )
    all_units = build_graph_extraction_units(raw_chunks, extraction_unit=extraction_unit)
    total_chunks = len(all_units)
    target_count = compute_chunk_target_count(
        total_chunks,
        chunk_ratio=chunk_ratio,
        chunk_limit=chunk_limit,
    )
    units: list[GraphExtractionUnit] = _sample_units_evenly(all_units, target_count)
    target_total = len(units)
    completed_before = done_unit_ids | declined_unit_ids
    non_empty_units = [
        u for u in units if u.content.strip() and u.unit_id not in completed_before
    ]
    if resume and completed_before:
        logger.info(
            "断点续跑图谱抽取 source=%s：跳过已完成/拒答 %d 个，剩余 %d 个",
            source_id,
            len(completed_before),
            len(non_empty_units),
        )

    entities_count = prior_entities
    relations_count = prior_relations
    processed_chunks = len(done_unit_ids)
    declined_chunks = len(declined_unit_ids)
    failed_chunks = 0
    since_commit = 0
    cp_interval = max(1, int(checkpoint_interval or 1))
    last_runtime_exc: Exception | None = None
    if on_progress is not None:
        on_progress(
            processed_chunks + declined_chunks,
            target_total,
            0,
            entities_count,
            relations_count,
        )

    def _flush_checkpoint(*, force: bool = False) -> None:
        nonlocal since_commit
        if checkpoint_dir is None:
            return
        if not force and since_commit < cp_interval:
            return
        session.commit()
        _save_graph_checkpoint(
            checkpoint_dir,
            knowledge_base_id=knowledge_base_id,
            source_id=source_id,
            chunk_ratio=chunk_ratio,
            chunk_limit=chunk_limit,
            extraction_unit=extraction_unit,
            done_unit_ids=done_unit_ids,
            declined_unit_ids=declined_unit_ids,
            entities_extracted=entities_count,
            relations_extracted=relations_count,
        )
        since_commit = 0

    def _run_llm_for_unit(
        unit: GraphExtractionUnit,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if extraction_mode == "two_stage":
            return _call_two_stage_llm(
                unit.content,
                invoke_fn=invoke_fn,
                entity_types=entity_types,
            )
        return _call_single_stage_llm(
            unit.content,
            invoke_fn=invoke_fn,
            invoke_messages_fn=invoke_messages_fn,
            extract_config=extract_config,
        )

    def _handle_unit_outcome(
        unit: GraphExtractionUnit,
        nodes: list[dict[str, Any]] | None,
        rels: list[dict[str, Any]] | None,
        exc: Exception | None,
    ) -> None:
        nonlocal entities_count, relations_count, processed_chunks
        nonlocal declined_chunks, failed_chunks, since_commit, last_runtime_exc
        if exc is None:
            assert nodes is not None and rels is not None
            try:
                with session.begin_nested():
                    _persist_unit_graph(
                        session,
                        store=store,
                        knowledge_base_id=knowledge_base_id,
                        source_id=source_id,
                        unit=unit,
                        nodes=nodes,
                        relations=rels,
                    )
                done_unit_ids.add(unit.unit_id)
                entities_count += len(nodes)
                relations_count += len(rels)
                processed_chunks += 1
                since_commit += 1
                _flush_checkpoint()
            except JobCancelledError:
                raise
            except (IntegrityError, OperationalError) as db_exc:
                failed_chunks += 1
                last_runtime_exc = db_exc
                logger.warning(
                    "跳过单元 %s（图谱数据库错误，已回滚保存点）：%s",
                    unit.unit_id,
                    db_exc,
                )
        elif isinstance(exc, JobCancelledError):
            raise exc
        elif isinstance(exc, ModelDeclinedError):
            # 对齐 WeKnora issue #3600：目录/无实体块拒答直接跳过，不计入失败或重试
            declined_unit_ids.add(unit.unit_id)
            declined_chunks += 1
            since_commit += 1
            _flush_checkpoint()
            logger.info("跳过单元 %s（模型拒答）：%s", unit.unit_id, exc)
        elif isinstance(exc, (ValueError, json.JSONDecodeError, TypeError)):
            failed_chunks += 1
            logger.warning("跳过单元 %s（图谱解析错误）：%s", unit.unit_id, exc)
        else:
            failed_chunks += 1
            last_runtime_exc = exc
            logger.warning("跳过单元 %s（图谱抽取错误）：%s", unit.unit_id, exc)

        if on_progress is not None:
            on_progress(
                processed_chunks + failed_chunks + declined_chunks,
                target_total,
                failed_chunks,
                entities_count,
                relations_count,
            )

    workers = max(1, min(int(concurrency or 1), target_total or 1))

    try:
        if workers <= 1 or len(non_empty_units) <= 1:
            for unit in non_empty_units:
                if check_cancel_fn is not None:
                    check_cancel_fn()
                nodes_res: list[dict[str, Any]] | None = None
                rels_res: list[dict[str, Any]] | None = None
                call_exc: Exception | None = None
                try:
                    nodes_res, rels_res = _run_llm_for_unit(unit)
                except Exception as exc:
                    call_exc = exc
                _handle_unit_outcome(unit, nodes_res, rels_res, call_exc)
        else:
            # 有界滑动窗口并发调 LLM，主线程按原 sequence 顺序写库，避免 PMI 抖动与死锁
            window = min(len(non_empty_units), max(workers, workers * 2))
            executor = ThreadPoolExecutor(max_workers=workers)
            pending: deque[
                tuple[
                    GraphExtractionUnit,
                    Future[tuple[list[dict[str, Any]], list[dict[str, Any]]]],
                ]
            ] = deque()
            next_idx = 0
            cancelled = False
            try:
                while next_idx < len(non_empty_units) and len(pending) < window:
                    if check_cancel_fn is not None:
                        check_cancel_fn()
                    u = non_empty_units[next_idx]
                    pending.append((u, executor.submit(_run_llm_for_unit, u)))
                    next_idx += 1

                while pending:
                    u, fut = pending.popleft()
                    nodes_res = None
                    rels_res = None
                    call_exc = None
                    while True:
                        if check_cancel_fn is not None:
                            check_cancel_fn()
                        try:
                            nodes_res, rels_res = fut.result(timeout=0.5)
                            break
                        except FuturesTimeoutError:
                            continue
                        except Exception as exc:
                            call_exc = exc
                            break
                    _handle_unit_outcome(u, nodes_res, rels_res, call_exc)

                    while next_idx < len(non_empty_units) and len(pending) < window:
                        if check_cancel_fn is not None:
                            check_cancel_fn()
                        nu = non_empty_units[next_idx]
                        pending.append((nu, executor.submit(_run_llm_for_unit, nu)))
                        next_idx += 1
            except JobCancelledError:
                cancelled = True
                for _, fut in pending:
                    fut.cancel()
                raise
            finally:
                executor.shutdown(wait=not cancelled, cancel_futures=cancelled)
    except JobCancelledError:
        _flush_checkpoint(force=True)
        raise

    # 全部单元都失败且存在模型/数据库级异常时向上抛出，避免把完全失败的图谱误标为 ready
    if processed_chunks == 0 and failed_chunks > 0 and last_runtime_exc is not None:
        _flush_checkpoint(force=True)
        raise last_runtime_exc
    if checkpoint_dir is not None:
        session.commit()
        if failed_chunks > 0:
            _flush_checkpoint(force=True)
        else:
            _clear_graph_checkpoint(
                checkpoint_dir, knowledge_base_id=knowledge_base_id, source_id=source_id
            )
    else:
        session.flush()
    return {
        "total_chunks": total_chunks,
        "target_chunks": target_total,
        "chunks_processed": processed_chunks,
        "chunks_declined": declined_chunks,
        "chunks_failed": failed_chunks,
        "entities_extracted": entities_count,
        "relations_extracted": relations_count,
    }


def delete_source_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    source_id: str,
    graph_store: GraphStore | None = None,
) -> dict[str, int]:
    """通过 GraphStore 精准撤回单个来源文档的图谱贡献（默认遵循 NEO4J_ENABLE 配置）。"""
    store: GraphStore = graph_store or get_graph_store(session)
    return store.delete_source_graph(
        knowledge_base_id=knowledge_base_id,
        source_id=source_id,
    )


def rebuild_kb_graph(
    session: Session,
    *,
    knowledge_base_id: str,
    invoke_fn: Callable[[str], str],
    invoke_messages_fn: Callable[[list[dict[str, str]]], tuple[str, str | None]] | None = None,
    entity_types: Sequence[str] | None = None,
    chunk_ratio: float = DEFAULT_GRAPH_CHUNK_RATIO,
    extraction_mode: str = DEFAULT_GRAPH_EXTRACTION_MODE,
    extraction_unit: str = DEFAULT_GRAPH_EXTRACTION_UNIT,
    concurrency: int = 1,
    extract_config: ExtractConfig | None = None,
    graph_store: GraphStore | None = None,
    on_progress: Callable[[dict[str, object]], None] | None = None,
    resume: bool = False,
    check_cancel_fn: Callable[[], None] | None = None,
    checkpoint_dir: Path | None = None,
) -> dict[str, int]:
    """构建/重建知识库图谱：resume=False 清库并重置状态，resume=True 跳过已有证据的就绪文档。"""
    from backend.db.graph_models import KgEntityEvidence

    store: GraphStore = graph_store or get_graph_store(session)
    all_ready_sources = list(
        session.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.knowledge_base_id == knowledge_base_id,
                KnowledgeSource.status == "ready",
            )
        ).all()
    )
    if not resume:
        store.clear_kb_graph(knowledge_base_id=knowledge_base_id)
        for src in all_ready_sources:
            src.graph_status = "pending"
            src.graph_error = None
            _clear_graph_checkpoint(
                checkpoint_dir, knowledge_base_id=knowledge_base_id, source_id=src.id
            )
        session.commit()
        sources = all_ready_sources
        skipped_ready = 0
    else:
        ev_source_ids = set(
            session.scalars(
                select(KgEntityEvidence.source_id).where(
                    KgEntityEvidence.knowledge_base_id == knowledge_base_id
                )
            ).all()
        )
        sources = [
            src
            for src in all_ready_sources
            if not (src.graph_status == "ready" and src.id in ev_source_ids)
        ]
        skipped_ready = len(all_ready_sources) - len(sources)

    totals = {
        "sources_total": len(all_ready_sources),
        "sources_skipped": skipped_ready,
        "sources_processed": 0,
        "sources_failed": 0,
        "chunks_processed": 0,
        "chunks_declined": 0,
        "chunks_failed": 0,
        "entities": 0,
        "relations": 0,
    }
    source_meta = [(src.id, src.filename) for src in sources]
    # 预统计全部 ready 文档目标抽样单元总数，用于跨文档全局百分比与 ETA 估算
    total_chunks_all = 0
    for src_id, _ in source_meta:
        all_src_units = build_graph_extraction_units(
            list(
                session.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.source_id == src_id)
                    .order_by(KnowledgeChunk.sequence)
                ).all()
            ),
            extraction_unit=extraction_unit,
        )
        total_chunks_all += compute_chunk_target_count(
            len(all_src_units),
            chunk_ratio=chunk_ratio,
        )

    completed_chunks_before = 0
    if on_progress is not None:
        on_progress(
            {
                "current": 0,
                "total": total_chunks_all,
                "doc_index": 0,
                "doc_total": len(source_meta),
                "filename": "",
                "entities": 0,
                "relations": 0,
                "failed_chunks": 0,
                "sources_failed": 0,
            }
        )

    for doc_idx, (src_id, filename) in enumerate(source_meta, start=1):
        if check_cancel_fn is not None:
            check_cancel_fn()
        src = session.get(KnowledgeSource, src_id)
        if src is None:
            continue
        src.graph_status = "building"
        src.graph_error = None
        session.commit()

        last_src_done = 0
        last_src_target = 0

        def _on_src_progress(
            done: int,
            target: int,
            failed: int,
            ents: int,
            rels: int,
            _doc_idx: int = doc_idx,
            _filename: str = filename,
            _base_done: int = completed_chunks_before,
        ) -> None:
            nonlocal last_src_done, last_src_target
            last_src_done = done
            last_src_target = target
            if on_progress is not None:
                on_progress(
                    {
                        "current": _base_done + done,
                        "total": total_chunks_all,
                        "doc_index": _doc_idx,
                        "doc_total": len(source_meta),
                        "filename": _filename,
                        "doc_done": done,
                        "doc_target": target,
                        "entities": totals["entities"] + ents,
                        "relations": totals["relations"] + rels,
                        "failed_chunks": totals["chunks_failed"] + failed,
                        "sources_failed": totals["sources_failed"],
                    }
                )

        try:
            res = extract_source_graph(
                session,
                knowledge_base_id=knowledge_base_id,
                source_id=src_id,
                invoke_fn=invoke_fn,
                invoke_messages_fn=invoke_messages_fn,
                entity_types=entity_types,
                chunk_ratio=chunk_ratio,
                extraction_mode=extraction_mode,
                extraction_unit=extraction_unit,
                concurrency=concurrency,
                extract_config=extract_config,
                graph_store=store,
                on_progress=_on_src_progress,
                check_cancel_fn=check_cancel_fn,
                resume=resume,
                checkpoint_dir=checkpoint_dir,
            )
            src.graph_status = "ready"
            src.graph_error = None
            session.commit()
            totals["sources_processed"] += 1
            totals["chunks_processed"] += res["chunks_processed"]
            totals["chunks_declined"] += res.get("chunks_declined", 0)
            totals["chunks_failed"] += res["chunks_failed"]
            totals["entities"] += res["entities_extracted"]
            totals["relations"] += res["relations_extracted"]
            completed_chunks_before += res["target_chunks"]
        except JobCancelledError:
            session.rollback()
            refreshed = session.get(KnowledgeSource, src_id)
            if refreshed is not None:
                refreshed.graph_status = "failed"
                refreshed.graph_error = "图谱构建已取消"
                session.commit()
            raise
        except Exception as exc:
            session.rollback()
            refreshed = session.get(KnowledgeSource, src_id)
            if refreshed is not None:
                refreshed.graph_status = "failed"
                refreshed.graph_error = f"{type(exc).__name__}: {exc}"[:500]
                session.commit()
            totals["sources_failed"] += 1
            completed_chunks_before += last_src_target or last_src_done
            logger.warning("重建来源图谱失败 source=%s：%s", src_id, exc)
    return totals
