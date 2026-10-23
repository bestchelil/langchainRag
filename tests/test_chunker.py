"""chunker 切分逻辑单测：不依赖 MySQL、不联网。"""

import unittest

from backend.app.services.chunker import (
    chunk_text,
    estimate_tokens,
    split_recursive,
    split_semantic,
)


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


if __name__ == "__main__":
    unittest.main()
