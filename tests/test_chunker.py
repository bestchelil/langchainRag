"""chunker 切分逻辑单测：不依赖 MySQL、不联网。"""

import unittest

from backend.app.services.chunker import (
    chunk_blocks,
    chunk_parent_child,
    chunk_text,
    estimate_tokens,
    split_recursive,
    split_semantic,
)
from backend.app.services.extractor import Block


class ChunkerTest(unittest.TestCase):
    def test_estimate_tokens_counts_cjk_and_ascii(self) -> None:
        self.assertEqual(estimate_tokens("你好，world"), 3)

    def test_recursive_keeps_sentence_ends(self) -> None:
        text = "第一句。第二句！第三句？"
        chunks = split_recursive(text, chunk_size=100, overlap=0)
        self.assertEqual("".join(c.content for c in chunks), text)

    def test_recursive_splits_long_text_into_multiple_chunks(self) -> None:
        text = "。".join(f"第{i}条政策内容" for i in range(200)) + "。"
        chunks = split_recursive(text, chunk_size=300, overlap=0)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c.content) <= 300 for c in chunks))

    def test_overlap_prepends_previous_tail(self) -> None:
        text = "x" * 200
        chunks = split_recursive(text, chunk_size=50, overlap=10)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c.content) <= 50 for c in chunks))
        self.assertEqual(chunks[1].content[:10], chunks[0].content[-10:])

    def test_semantic_requires_embed(self) -> None:
        # 没传 embed 时，chunk_text 走结构感知路径，不报错
        self.assertTrue(chunk_text("一句话。两句话。"))

    def test_semantic_splits_on_similarity_drop(self) -> None:
        def fake_embed(sentences: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] if "甲" in s else [0.0, 1.0] for s in sentences]

        text = "甲主题一。甲主题二。乙主题。"
        chunks = split_semantic(text, embed=fake_embed, threshold=0.5, min_chunk_chars=1)
        self.assertEqual(len(chunks), 2)
        self.assertIn("甲主题一", chunks[0].content)
        self.assertIn("甲主题二", chunks[0].content)
        self.assertIn("乙主题", chunks[1].content)

    def test_chunk_parent_child_structure(self) -> None:
        parents = chunk_parent_child("第一段。" * 200 + "\n\n" + "第二段。" * 200)
        self.assertGreaterEqual(len(parents), 2)
        seqs = [c.seq for p in parents for c in p.children]
        self.assertEqual(seqs, list(range(len(seqs))))  # 子块序号全文档连续
        for p in parents:
            self.assertTrue(all(c.parent_seq == p.seq for c in p.children))
            # 子块是父块的再切分，首子块内容应包含在父块内容中
            self.assertIn(p.children[0].content, p.content)

    def test_chunk_parent_child_short_text(self) -> None:
        """短文本：单父块单子块，内容原样。"""
        parents = chunk_parent_child("一句话。")
        self.assertEqual(len(parents), 1)
        self.assertEqual(len(parents[0].children), 1)
        self.assertEqual(parents[0].children[0].content, "一句话。")

    def test_chunk_blocks_code_branch_verbatim_and_line_split(self) -> None:
        """code 块：父块 verbatim 完整，子块按换行切（不打碎缩进/换行）。"""
        code = "def f():\n    return 1\ndef g():\n    return 2"
        blocks = [
            Block(page=3, bbox=(0.0, 0.0, 100.0, 50.0), block_type="code", text=code, anchor_id="c1")
        ]
        parents = chunk_blocks(
            blocks, parent_size=1200, parent_overlap=0, child_size=10, child_overlap=0
        )
        self.assertEqual(len(parents), 1)
        p = parents[0]
        self.assertEqual(p.block_type, "code")
        self.assertEqual(p.content, code)  # 父块原样保留，含换行/缩进
        self.assertEqual(p.anchor_id, "c1")
        self.assertEqual(p.page, 3)
        self.assertGreater(len(p.children), 1)  # 多行代码切成多个子块
        # 子块按换行拼接还原原文（block 内换行未被 split_recursive 打碎）
        self.assertEqual("\n".join(c.content for c in p.children), code)
        self.assertTrue(all(c.parent_seq == p.seq for c in p.children))

    def test_chunk_blocks_empty_code_skipped(self) -> None:
        parents = chunk_blocks(
            [Block(page=1, bbox=None, block_type="code", text="   ", anchor_id=None)],
            parent_size=1200,
            parent_overlap=0,
            child_size=250,
            child_overlap=50,
        )
        self.assertEqual(parents, [])


if __name__ == "__main__":
    unittest.main()
