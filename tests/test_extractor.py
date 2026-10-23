import unittest
from pathlib import Path

from docx import Document

from backend.app.services.extractor import extract_text


class ExtractorTest(unittest.TestCase):
    def test_txt(self) -> None:
        path = Path(__file__).resolve().parent / ".tmp" / "extract.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("你好，政务", encoding="utf-8")
        self.assertEqual(extract_text(path, "txt"), "你好，政务")

    def test_docx(self) -> None:
        path = Path(__file__).resolve().parent / ".tmp" / "extract.docx"
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = Document()
        doc.add_paragraph("第一段")
        doc.add_paragraph("第二段")
        doc.save(str(path))  # Path 转换为 str
        text = extract_text(path, "docx")
        self.assertIn("第一段", text)
        self.assertIn("第二段", text)


if __name__ == "__main__":
    unittest.main()
