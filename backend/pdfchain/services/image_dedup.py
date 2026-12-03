# -*- coding: utf-8 -*-
"""图片后处理：内容去重 + 页眉/页脚重复图过滤。

V1.0 的图片提取会把 PDF 里每页的页眉 Logo、装饰图形等逐页各存一份，
这些"内容相同、每页都出现"的图片对结构化解析没有价值。这里在解析之后、
序列化之前做两步处理：

1. 内容去重（dedup）：对相同内容（SHA256）的图片只保留第一个文件，
   其余 Image 元素的 image_path 复用第一个文件并删除多余文件。
2. 页眉/页脚重复图过滤（filter_repeating）：若某个相同内容出现在
   >= repeating_page_ratio * page_count 个不同页面上，视为页眉/页脚装饰图，
   整组从结果中移除并删除对应文件。
"""
from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from typing import Any

from ..models.document import ElementData


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def deduplicate_images(
    elements: list[ElementData],
    page_count: int | None,
    dedup: bool = True,
    filter_repeating: bool = True,
    repeating_page_ratio: float = 0.9,
) -> tuple[list[ElementData], dict[str, Any]]:
    """图片去重 + 页眉/页脚重复图过滤，返回 (处理后的元素列表, 统计)。

    - dedup=True：重复内容只保留第一个文件，其余复用并删文件。
    - filter_repeating=True：跨页重复出现（>= 90% 页）的图整组剔除。
    """
    image_elems = [e for e in elements if e.category == "Image"]

    # path -> hash；同时按 hash 分组
    path_hash: dict[str, str] = {}
    groups: dict[str, list[ElementData]] = defaultdict(list)
    for e in image_elems:
        p = e.image_path
        if p and os.path.exists(p):
            h = path_hash.get(p) or _sha256_file(p)
            path_hash[p] = h
            groups[h].append(e)
        else:
            groups[""].append(e)  # 无文件/缺失，单独一组，不去重

    remove_hashes: set[str] = set()
    first_kept_path: dict[str, str] = {}
    total_pages = page_count or 0

    for h, group in groups.items():
        if not h:
            continue
        pages = {e.page_number for e in group if e.page_number is not None}
        is_repeating = (
            filter_repeating   #是否启用重复图片过滤
            and total_pages > 0   #总页数大于0
            and len(pages) >= repeating_page_ratio * total_pages   #在>=该比例页数上出现视为页眉/页脚图
        )
        if is_repeating:
            remove_hashes.add(h)   #去重
        else:
            first_kept_path[h] = group[0].image_path or ""

    result: list[ElementData] = []
    removed_elem_count = 0
    removed_file_count = 0
    dedup_count = 0

    for e in elements:
        if e.category != "Image":
            result.append(e)
            continue
        p = e.image_path
        h = path_hash.get(p) if p else ""
        if h and h in remove_hashes:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                    removed_file_count += 1
                except OSError:
                    pass
            removed_elem_count += 1
            continue
        if dedup and h and h in first_kept_path:
            first = first_kept_path[h]
            if p and first and p != first:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                e.image_path = first
                dedup_count += 1
        result.append(e)

    stats = {
        "image_elements": len(image_elems),
        "removed_repeating_elements": removed_elem_count,
        "removed_repeating_files": removed_file_count,
        "deduped_elements": dedup_count,
        "kept_image_elements": len(image_elems) - removed_elem_count,
    }
    return result, stats
