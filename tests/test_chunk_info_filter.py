"""图谱抽取与 Auto-Wiki 使用的低信息切片过滤单元测试。"""

from types import SimpleNamespace
from typing import Any, cast

from backend.app.services.chunker import (
    filter_informative_chunks,
    is_low_info_chunk_text,
    is_toc_like_text,
)
from backend.app.services.graph_rag.extractor import (
    build_graph_extraction_units,
    select_graph_chunks,
)
from backend.db.knowledge_models import KnowledgeChunk


def _chunk(seq: int, content: str, *, role: str = "child", parent_id: str | None = None):
    return SimpleNamespace(
        id=f"c-{seq}",
        sequence=seq,
        content=content,
        chunk_role=role,
        parent_id=parent_id,
    )


def test_is_toc_like_text_detects_dot_leaders_and_page_numbers():
    toc = (
        "目录\n"
        "第一章 开发环境搭建 ........ 5\n"
        "第二章 GPIO 基础实验 ........ 12\n"
        "第三章 PWM 控制 ............ 24\n"
    )
    assert is_toc_like_text(toc) is True
    assert is_low_info_chunk_text(toc) is True


def test_is_low_info_skips_image_only_and_short_cover():
    assert is_low_info_chunk_text("![page_1](/api/knowledge-bases/kb1/assets/s1/p1.png)") is True
    assert is_low_info_chunk_text("ESP32-S3 使用指南 V1.1") is True
    # 即使内容较短，结构化代码块或表格仍应视为高信息切片
    assert is_low_info_chunk_text("```c\nint x = 1;\n```") is False
    assert is_low_info_chunk_text("| A | B |\n| --- | --- |\n| 1 | 2 |") is False


def test_filter_informative_chunks_dedupes_and_falls_back():
    body = "ESP32-S3 是一款集成 2.4 GHz Wi-Fi 和蓝牙 5 (LE) 的 MCU 芯片，支持丰富外设接口。"
    items = [
        "![logo](/api/knowledge-bases/kb1/assets/s1/logo.png)",
        "V1.1 仅适用本开发板",
        body,
        f"![dup](/api/knowledge-bases/kb1/assets/s1/p2.png)\n{body}",
    ]
    kept = filter_informative_chunks(items, get_text=lambda s: s)
    assert kept == [body]

    # 当所有切片都会被过滤掉时触发安全兜底
    only_short = ["封面标题 V1.0", "版权声明"]
    assert filter_informative_chunks(only_short, get_text=lambda s: s) == only_short


def test_graph_extractor_skips_toc_and_duplicate_chunks():
    body = "正点原子 DNESP32S3 开发板支持 Arduino 开发环境，提供完整的 GPIO、UART 与 I2C 示例工程。"
    chunks = [
        _chunk(0, "![page_1](local://p1.png)"),
        _chunk(
            1,
            "目录\n1.1 简介 ...... 1\n1.2 安装 ...... 3\n1.3 运行 ...... 6\n",
        ),
        _chunk(2, body),
        _chunk(3, f"![page_3](local://p3.png)\n{body}"),
    ]
    selected = select_graph_chunks(cast(list[KnowledgeChunk], chunks))
    assert [c.id for c in selected] == ["c-2"]

    units = build_graph_extraction_units(
        cast(list[KnowledgeChunk], cast(list[Any], chunks)),
        extraction_unit="parent_mapped",
    )
    assert [u.unit_id for u in units] == ["c-2"]
