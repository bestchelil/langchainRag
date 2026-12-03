# -*- coding: utf-8 -*-
"""页眉/页脚去噪：删除每页重复出现的"文档标题标识"、页码等噪声元素。

背景
----
PDF 排版里每页顶部通常印着文档/章节名（页眉，如「XX 硬件参考手册」），
底部印着页码。hi_res 版面模型会把它们识别成元素，而且类型很不稳定：
同一条页眉在不同页可能是 Title / Header / Image / NarrativeText。

后果：后续做标题树、Parent-Child Chunk 时，每页都会冒出一个假 Title，
章节层级被切碎；页码则混进正文/表格。

所以这里在「解析之后、序列化之后、其余后处理之前」做一次元素级过滤：
判据不是"文本长什么样"，而是"位置 + 跨页重复"，因此不会误删正文。

四条规则（任一命中即删）
------------------------
1. repeating_band_text：同一（去掉空白/末尾页码后的）文本在同一版带内
   出现在 >= max(min_repeat_pages, repeat_ratio * 页数) 个不同页上 → 页眉/页脚。
2. consecutive_band_text：同一短文本在同一版带内连续出现在 >= consecutive_min_pages
   个页上（用于"每章换一次"的运行页眉，如「第二章 实验平台硬件资源详解」）。
3. page_number：整条文本就是页码（1 / IV / - 3 - / 第 3 页 / Page 3 / 3/24），
   且落在页脚（或页眉）版带内。
4. header_footer_category：Unstructured 自己标成 Header（位于页眉带）或
   Footer（位于页脚带）的元素。

安全边界
--------
- 只删"完全落在版带内"的元素（y_max <= top_ratio 或 y_min >= bottom_ratio），
  跨越版带边界、压进正文区的元素一律保留。
- Table 元素永不删除（可能带 text_as_html）。
- 被删的 Image 元素，其图片文件在"没有其他元素引用"时才删除，避免留下孤儿文件。
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from collections import defaultdict
from typing import Any

from ..models.document import ElementData

# 页码样式：1 / 12 / IV / iv / - 3 - / 第 3 页 / 共 24 页 / Page 3 / 3/24 / P.3
_PAGE_NUMBER_RE = re.compile(
    r"^\s*[-–—－·|]?\s*(?:"
    r"\d{1,4}"
    r"|[IVXLCDM]{1,7}"
    r"|第\s*\d{1,4}\s*页(?:\s*[/，,]?\s*共\s*\d{1,4}\s*页)?"
    r"|(?:page|p\.)\s*\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?"
    r"|\d{1,4}\s*/\s*\d{1,4}"
    r")\s*[-–—－·|]?\s*$",
    re.IGNORECASE,
)

_SENTENCE_END = "。；;，,、：:"


def _norm_key(text: str) -> str:
    """归一化文本，用于跨页比对。

    - NFKC（全角→半角）、去所有空白
    - 去掉首尾装饰符（| · • - 等）
    - 文本足够长（> 8 字符）时去掉末尾页码，兼容「页眉 + 页码」同条的情况
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"^[-–—·|•]+", "", s)
    s = re.sub(r"[-–—·|•]+$", "", s)
    if len(s) > 8:
        s = re.sub(r"\d{1,4}$", "", s)
        s = re.sub(r"[-–—·|•]+$", "", s)
    return s.lower()


def _band(
    element: ElementData,
    top_ratio: float,
    bottom_ratio: float,
) -> str | None:
    """判断元素落在哪个版带：'top' / 'bottom' / None（不在版带内或无法判断）。"""
    coords = element.coordinates or {}
    points = coords.get("points") or []
    height = coords.get("layout_height") or 0
    if not points or not height:
        return None
    ys = []
    for p in points:
        try:
            ys.append(float(p[1]))
        except (TypeError, IndexError, ValueError):
            continue
    if not ys:
        return None
    y_min, y_max = min(ys) / height, max(ys) / height
    if y_max <= top_ratio:
        return "top"
    if y_min >= bottom_ratio:
        return "bottom"
    return None


def _is_page_number(text: str) -> bool:
    """判断文本是否为页码。"""
    return bool(_PAGE_NUMBER_RE.match(text or ""))


def _looks_like_prose(text: str) -> bool:
    """像正文句子（带句末标点或较长）的文本，不参与页眉/页脚判定。

    PDF 里偶尔有"页顶重复出现的正文长句"（例如跨页续写的段落被切成两条），
    用这条保护规则避免误删。
    """
    t = (text or "").strip()
    if not t:
        return False
    return t.endswith(tuple(_SENTENCE_END)) or len(t) > 60


def _has_consecutive_run(pages: list[int], min_pages: int) -> bool:
    """页号列表里是否存在长度 >= min_pages 的连续段。"""
    if len(pages) < min_pages:
        return False
    pages = sorted(set(pages))
    run = 1
    for prev, cur in zip(pages, pages[1:]):
        run = run + 1 if cur == prev + 1 else 1
        if run >= min_pages:
            return True
    return run >= min_pages


def filter_header_footer(
    elements: list[ElementData],
    page_count: int | None,
    enabled: bool = True,
    top_ratio: float = 0.12,
    bottom_ratio: float = 0.90,
    repeat_ratio: float = 0.5,
    min_repeat_pages: int = 3,
    consecutive_min_pages: int = 3,
    strip_category_noise: bool = True,
) -> tuple[list[ElementData], dict[str, Any]]:
    """删除页眉/页脚噪声元素，返回 (保留的元素列表, 统计信息)。

    page_count 为 None 时退化为 min_repeat_pages 作为重复页数门槛。
    """
    if not enabled or not elements:
        return list(elements), {
            "noise_elements": 0,
            "removed": 0,
            "removed_files": 0,
            "removed_by_rule": {},
            "records": [],
        }

    total_pages = page_count or 0
    repeat_threshold = max(min_repeat_pages, math.ceil(repeat_ratio * total_pages)) if total_pages else min_repeat_pages

    # 1) 收集候选：落在版带内、可安全删除的元素
    candidates: dict[int, tuple[str, str, str]] = {}  # id(element) -> (band, key, reason)
    band_groups: dict[tuple[str, str], list[int]] = defaultdict(list)  # (band,key) -> pages

    """
    1. 遍历所有解析出来的文档元素。
    2. 判断元素位于页面顶部、底部还是正文区域，并识别可能的噪声。
    3. 统计相同文本在页面顶部或底部出现的页码，为后续判断重复页眉、页脚做准备。
    """
    for element in elements:
        text = element.text or ""
        band = _band(element, top_ratio, bottom_ratio)
        reason = ""
        key = _norm_key(text)

        if band == "bottom" and _is_page_number(text):
            reason = "page_number"
        elif strip_category_noise and band == "top" and element.category == "Header":
            reason = "header_category"
        elif strip_category_noise and band == "bottom" and element.category == "Footer":
            reason = "footer_category"

        if band and key and element.page_number is not None:
            band_groups[(band, key)].append(int(element.page_number))

        candidates[id(element)] = (band, key, reason)

    # 2) 跨页重复 / 连续重复 → 页眉页脚
    repeating: set[tuple[str, str]] = set()
    consecutive: set[tuple[str, str]] = set()
    for group_key, pages in band_groups.items():
        if len(set(pages)) >= repeat_threshold:
            repeating.add(group_key)
        elif _has_consecutive_run(pages, consecutive_min_pages):
            consecutive.add(group_key)

    result: list[ElementData] = []
    removed_elements: list[ElementData] = []
    records: list[dict[str, Any]] = []
    removed_by_rule: dict[str, int] = defaultdict(int)

    for element in elements:
        band, key, reason = candidates.get(id(element), (None, "", ""))
        if element.category == "Table":
            # 表格永不删除（可能携带 text_as_html，删了会丢结构）
            result.append(element)
            continue

        rule = reason
        if not rule and band and key and not _looks_like_prose(element.text or ""):
            if (band, key) in repeating:
                rule = "repeating_band_text"
            elif (band, key) in consecutive:
                # 连续重复只对"短、不带句末标点"的文本生效，避免误伤正文段落
                text = (element.text or "").strip()
                if len(text) <= 40:
                    rule = "consecutive_band_text"

        if not rule:
            result.append(element)
            continue

        removed_by_rule[rule] += 1
        removed_elements.append(element)
        #记录
        records.append(
            {
                "page_number": element.page_number,
                "category": element.category,
                "band": band,
                "rule": rule,
                "text": (element.text or "").strip(),
            }
        )

    # 3) 清理被删 Image 的孤儿文件（仍被其他元素引用则保留）
    referenced = {e.image_path for e in result if e.image_path}
    removed_files = 0
    for element in removed_elements:
        path = element.image_path
        if not path or path in referenced:
            continue
        if os.path.exists(path):
            try:
                os.remove(path)
                removed_files += 1
            except OSError:
                pass

    stats = {
        "noise_elements": len(records),
        "removed": len(records),
        "removed_files": removed_files,
        "removed_by_rule": dict(removed_by_rule),
        "repeat_threshold": repeat_threshold,
        "records": records,
    }
    return result, stats


def save_noise_report(
    records: list[dict[str, Any]],
    path: Any,
    pdf_name: str = "",
    stats: dict[str, Any] | None = None,
) -> Any:
    """把被判为页眉/页脚的条目写成 Markdown，供人工检查删得对不对。"""
    from pathlib import Path

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stats = stats or {}
    lines = [
        f"# 页眉/页脚去噪清单：{pdf_name}",
        "",
        f"- 删除元素数：{stats.get('removed', len(records))}",
        f"- 删除图片文件：{stats.get('removed_files', 0)}",
        f"- 重复页数门槛：{stats.get('repeat_threshold', '-')}",
        "",
        "| 页码 | 类型 | 版带 | 规则 | 文本 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in records:
        text = str(r.get("text", "")).replace("|", "\\|").replace("\n", " ")
        if len(text) > 80:
            text = text[:80] + "…"
        lines.append(
            f"| {r.get('page_number')} | {r.get('category')} | {r.get('band')} | "
            f"{r.get('rule')} | {text} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
