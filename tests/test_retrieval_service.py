"""retrieval_service 纯函数单测：RRF 融合与预算合并，不碰 Milvus、不碰 MySQL。"""

import unittest

from backend.app.services.retrieval_service import (
    ParentBlock,
    merge_with_budget,
    protect_dense_head,
    rrf_fuse,
)


class RetrievalServiceTest(unittest.TestCase):
    def test_rrf_prefers_dual_path_hits(self) -> None:
        fused = rrf_fuse(
            [{"id": "a", "score": 0.9}, {"id": "b", "score": 0.8}],
            [{"id": "b", "score": 8.0}, {"id": "c", "score": 6.0}],
            k=60,
        )
        # b 双路命中夺冠：语义路第 2 名 + 字面路第 1 名，融合分叠加
        self.assertEqual([f["id"] for f in fused], ["b", "a", "c"])
        self.assertAlmostEqual(fused[0]["rrf_score"], 1 / 61 + 1 / 62)

    def test_dense_head_protection_preserves_rrf_head_and_raw_scores(self) -> None:
        dense = [{"id": name, "score": 1.0} for name in "abxyz"]
        sparse = [{"id": name, "score": 1.0} for name in "xyz"]
        fused = rrf_fuse(dense, sparse)
        self.assertEqual([r["id"] for r in fused], list("xyzab"))
        result = protect_dense_head(fused, top_k=4)
        self.assertEqual([r["id"] for r in result], list("xyabz"))
        self.assertEqual([r["rank"] for r in result], list(range(1, 6)))
        self.assertEqual(result[3]["rrf_score"], fused[4]["rrf_score"])
        self.assertEqual(fused[4]["rank"], 5)
        self.assertIs(protect_dense_head(fused, top_k=2), fused)
        self.assertIs(protect_dense_head(fused, top_k=5), fused)

    def test_budget_truncates_and_stops(self) -> None:
        parents = [
            ParentBlock("p1", "d1", 0, "甲" * 3000, False, "doc-a.pdf"),
            ParentBlock("p2", "d1", 1, "乙" * 3000, False, "doc-a.pdf"),
        ]
        chosen, used = merge_with_budget(parents, budget_chars=4000)
        self.assertEqual(len(chosen), 2)
        self.assertFalse(chosen[0].truncated)
        self.assertTrue(chosen[1].truncated)  # 第二块被截断补满预算
        self.assertLessEqual(used, 4000)

    def test_structured_budget_uses_complete_matching_view(self) -> None:
        view = {"content": "| function | description |\n| fn() | one row |", "page": 26,
                "bbox": None, "source_metadata": {"pages": [26], "strategy": "table_rows"}}
        block = ParentBlock("p1", "d1", 0, "whole table " * 100, False, "doc.pdf",
                            source_metadata={"pages": [25, 26]}, matching_views=[view])
        chosen, used = merge_with_budget([block], budget_chars=120)
        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0].content, view["content"])
        self.assertEqual(chosen[0].source_metadata, view["source_metadata"])
        self.assertTrue(chosen[0].truncated)
        self.assertLessEqual(used, 120)
        self.assertFalse(block.truncated)
        self.assertEqual(merge_with_budget([block], budget_chars=30), ([], 0))


if __name__ == "__main__":
    unittest.main()
