
# -*- coding: utf-8 -*-
"""
统一数据结构：
一个 PDF 对应一个 DocumentData，
每个解析元素对应一个 ElementData。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ElementData(BaseModel):
    """PDF 解析后的单个元素数据模型。"""

    element_id: str = Field(description="元素的唯一 ID")
    original_element_id: str | None = Field(default=None, description="原始元素的 ID")
    category: str = Field(description="元素的类别")
    text: str = Field(default="", description="文本内容")
    page_number: int | None = Field(default=None, description="元素所在的页码")
    category_depth: int | None = Field(default=None, description="元素类别的层级深度")
    coordinates: dict[str, Any] | None = Field(default=None, description="元素的坐标信息")
    text_as_html: str | None = Field(default=None, description="文本的 HTML 内容")
    image_path: str | None = Field(default=None, description="图像的文件路径")
    metadata: dict[str, Any] = Field(default_factory=dict, description="元素的元数据")


class DocumentData(BaseModel):
    """PDF 文档的数据模型。"""

    document_id: str = Field(description="文档的唯一 ID")
    file_name: str = Field(description="文件名称")
    file_path: str = Field(description="文件路径")
    file_size: int = Field(description="文件大小，单位为字节")
    page_count: int | None = Field(default=None, description="PDF 文档的总页数")
    element_count: int = Field(default=0, description="元素总数")
    elements: list[ElementData] = Field(default_factory=list, description="PDF 解析后的元素列表")