# -*- coding: utf-8 -*-
"""将 Unstructured Element 转换为统一的 ElementData。

注意：不同版本 Unstructured 的 Element / Metadata 字段可能存在差异，
这里全部采用安全读取，单个字段缺失不会导致整份 PDF 解析失败。
`metadata.to_dict()` 可能包含不可直接 JSON 序列化的对象，保存前需递归清洗。
"""

from __future__ import annotations

from typing import Any

from ..models.document import ElementData


def _json_safe(value: Any) -> Any:
    """递归清洗，确保结果可 JSON 序列化。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    # Path / Enum / 其他对象 -> 尽量转字符串
    try:
        return str(value)
    except Exception:
        return repr(value)


def _extract_coordinates(metadata: Any) -> dict[str, Any] | None:
    coords = getattr(metadata, "coordinates", None)
    if coords is None:
        return None
    # 优先使用官方 to_dict()，其返回 points / system / layout 尺寸。

    # hasattr  用于检测coords 对象是否有 to_dict() 方法
    if hasattr(coords, "to_dict"):
        try:
            raw = coords.to_dict()
            if isinstance(raw, dict):
                return {str(k): _json_safe(v) for k, v in raw.items()}
        except Exception:
            pass
    points = getattr(coords, "points", None)
    system = getattr(coords, "system", None)
    if points is None and system is None:
        return None
    return {
        "points": _json_safe(points),
        "system": str(system) if system is not None else None,
    }


def _extract_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    if hasattr(metadata, "to_dict"):
        try:
            raw = metadata.to_dict()
            if isinstance(raw, dict):
                return _json_safe(raw)
        except Exception:
            pass
    if hasattr(metadata, "fields"):
        try:
            return _json_safe(dict(metadata.fields))
        except Exception:
            pass
    return {}


def serialize_element(index: int, element: Any) -> ElementData:
    """把单个 Unstructured Element 转成 ElementData。

    index: 元素在集合中的顺序，用于生成 element_XXXXXX 形式的系统 ID。
    """
    metadata = getattr(element, "metadata", None)
    category = str(getattr(element, "category", None) or "UncategorizedText")

    original_id = None
    if hasattr(element, "id"):
        try:
            original_id = str(element.id)
        except Exception:
            original_id = None

    text = getattr(element, "text", None)
    if text is None:
        text = str(element) if element is not None else ""

    page_number = getattr(metadata, "page_number", None) if metadata is not None else None
    category_depth = getattr(metadata, "category_depth", None) if metadata is not None else None
    text_as_html = getattr(metadata, "text_as_html", None) if metadata is not None else None
    image_path = getattr(metadata, "image_path", None) if metadata is not None else None

    return ElementData(
        element_id=f"element_{index:06d}",
        original_element_id=original_id,
        category=category,
        text=str(text),
        page_number=page_number,
        category_depth=category_depth,
        coordinates=_extract_coordinates(metadata),
        text_as_html=text_as_html,
        image_path=str(image_path) if image_path else None,
        metadata=_extract_metadata(metadata),
    )
