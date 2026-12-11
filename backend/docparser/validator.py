"""输入合法性校验、文件真实类型魔数嗅探与 SHA-256 计算。"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

from backend.docparser.exceptions import (
    DocumentTooLargeError,
    InvalidDocumentError,
    UnsupportedFormatError,
)

SUPPORTED_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".pdf",
        ".docx",
        ".xlsx",
        ".xlsm",
        ".html",
        ".htm",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
    }
)


@dataclass(frozen=True)
class ValidatedInput:
    filename: str
    ext: str
    content: bytes
    sha256: str


def _validate_filename(raw_name: str) -> tuple[str, str]:
    name = raw_name.strip()
    if (
        not name
        or len(name) > 255
        or "/" in name
        or "\\" in name
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise InvalidDocumentError("无效的文件名")
    ext = Path(name).suffix.lower()
    if not ext or ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(f"不支持的文件类型: {ext or '<none>'}")
    return name, ext


def _sniff_content(content: bytes, ext: str) -> None:
    if ext == ".pdf":
        if not content.startswith(b"%PDF-"):
            raise InvalidDocumentError("文件内容与 .pdf 扩展名不符")
        return

    if ext in {".docx", ".xlsx", ".xlsm"}:
        if not content.startswith(b"PK\x03\x04"):
            raise InvalidDocumentError(f"文件内容与 {ext} 扩展名不符")
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                names = zf.namelist()
        except zipfile.BadZipFile as exc:
            raise InvalidDocumentError(f"{ext} 压缩结构损坏") from exc
        prefix = "word/" if ext == ".docx" else "xl/"
        if "[Content_Types].xml" not in names or not any(n.startswith(prefix) for n in names):
            raise InvalidDocumentError(f"文件内容不是有效的 {ext} 文档")
        return

    if ext == ".png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise InvalidDocumentError("文件内容与 .png 扩展名不符")
    if ext in {".jpg", ".jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        raise InvalidDocumentError(f"文件内容与 {ext} 扩展名不符")
    if ext == ".webp" and not (content[:4] == b"RIFF" and content[8:12] == b"WEBP"):
        raise InvalidDocumentError("文件内容与 .webp 扩展名不符")

    if ext in {".txt", ".md", ".markdown", ".html", ".htm"}:
        if b"\x00" in content:
            raise InvalidDocumentError("文本文件中包含非法空字节")
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidDocumentError("文本文件不是有效的 UTF-8 编码") from exc


def validate_and_sniff(
    content: bytes,
    *,
    filename: str,
    max_file_bytes: int = 20 * 1024 * 1024,
) -> ValidatedInput:
    """校验文件名、字节大小与真实类型，返回规范化输入与 SHA-256。"""
    if max_file_bytes <= 0:
        raise ValueError("max_file_bytes must be positive")
    clean_name, ext = _validate_filename(filename)
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise InvalidDocumentError("文档内容不能为空")
    raw = bytes(content)
    if len(raw) > max_file_bytes:
        raise DocumentTooLargeError(f"文件大小超过限制 ({max_file_bytes} bytes)")
    _sniff_content(raw, ext)
    sha256 = hashlib.sha256(raw).hexdigest()
    return ValidatedInput(filename=clean_name, ext=ext, content=raw, sha256=sha256)
