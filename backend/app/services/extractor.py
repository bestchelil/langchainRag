"""文档文本抽取：把已落盘的 txt/pdf/docx 抽成纯文本，供切分/向量化使用。"""

from pathlib import Path

import pypdf
from docx import Document


def extract_text(stored_path: Path, ext: str) -> str:
    """把已落盘文档抽取为纯文本。ext 为小写扩展名。"""

    ext = ext.lower()
    if ext == "txt":
        return stored_path.read_text(encoding="utf-8", errors="replace")
    if ext == "pdf":
        reader = pypdf.PdfReader(str(stored_path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if ext == "docx":
        doc = Document(str(stored_path))
        return "\n".join(p.text for p in doc.paragraphs)
    if ext == "doc":
        # 老 .doc 是 OLE2 二进制，pypdf/python-docx 都不支持；
        # 生产可上 antiword / LibreOffice 转换，本阶段返回空并记录即可。
        return ""
    raise ValueError(f"无法抽取文本的类型: {ext}")
