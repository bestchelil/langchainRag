# -*- coding: utf-8 -*-
"""validate_pdf 异常分支测试（对应 TC02/TC03/TC04 等）。

使用 unittest（无需额外依赖）。注意：本机 DSH 沙箱下 tempfile.mkdtemp 会创建
不可写目录，故这里用 os.mkdir 在 tests/ 下建临时目录。
"""
from __future__ import annotations

import os
import shutil
import unittest
import uuid
from pathlib import Path

from backend.pdfchain.parser.pdf_parser import validate_pdf

_BASE = Path(__file__).resolve().parent / ("_tmp_" + uuid.uuid4().hex[:8])


def setUpModule() -> None:
    os.mkdir(_BASE)  # 默认 mode，沙箱可写


def tearDownModule() -> None:
    shutil.rmtree(_BASE, ignore_errors=True)


class ValidatePdfTests(unittest.TestCase):
    def test_missing_file(self):
        missing = _BASE / "nope.pdf"
        with self.assertRaises(FileNotFoundError):
            validate_pdf(missing)

    def test_wrong_extension(self):
        f = _BASE / "note.txt"
        f.write_text("hello", encoding="utf-8")
        with self.assertRaises(ValueError):
            validate_pdf(f)

    def test_empty_pdf(self):
        f = _BASE / "empty.pdf"
        f.write_bytes(b"")
        with self.assertRaises(ValueError):
            validate_pdf(f)

    def test_directory(self):
        d = _BASE / "adir.pdf"
        d.mkdir()
        with self.assertRaises(ValueError):
            validate_pdf(d)

    def test_non_pdf_bytes_passes_validation(self):
        """校验只看存在/后缀/空/权限，不解析内容，故伪 PDF 也能通过校验。"""
        f = _BASE / "fake.pdf"
        f.write_bytes(b"this is not a real pdf")
        validate_pdf(f)  # 不应抛异常

    def test_unreadable(self):
        f = _BASE / "locked.pdf"
        f.write_bytes(b"%PDF-1.4")
        if os.name == "nt":
            self.skipTest("Windows 权限语义不同，跳过权限测试")
        f.chmod(0o000)
        try:
            with self.assertRaises(PermissionError):
                validate_pdf(f)
        finally:
            f.chmod(0o644)


if __name__ == "__main__":
    unittest.main()
