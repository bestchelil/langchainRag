"""multi_query 纯函数与回退单测（不碰真实 LLM、不碰 Milvus/MySQL）。"""

import unittest
from unittest import mock

from backend.app.config import get_settings
from backend.app.services import multi_query


class MultiQueryTest(unittest.TestCase):
    def test_parse_rewrites_plain_array(self) -> None:
        self.assertEqual(
            multi_query._parse_rewrites('["a", "b", "c"]', 3), ["a", "b", "c"]
        )

    def test_parse_rewrites_markdown_fence(self) -> None:
        self.assertEqual(
            multi_query._parse_rewrites('```json\n["改写1", "改写2"]\n```', 3),
            ["改写1", "改写2"],
        )

    def test_parse_rewrites_stringified_array(self) -> None:
        # 模型偶发把数组转义成字符串（外层多一层引号），剥一层再解析。
        self.assertEqual(
            multi_query._parse_rewrites('"[\\"a\\", \\"b\\"]"', 3), ["a", "b"]
        )

    def test_parse_rewrites_truncates_to_k(self) -> None:
        self.assertEqual(
            multi_query._parse_rewrites('["a", "b", "c", "d"]', 2), ["a", "b"]
        )

    def test_parse_rewrites_rejects_non_array_and_empty(self) -> None:
        self.assertEqual(multi_query._parse_rewrites("[]", 3), [])
        self.assertEqual(multi_query._parse_rewrites("", 3), [])
        self.assertEqual(multi_query._parse_rewrites("不是 JSON", 3), [])
        self.assertEqual(multi_query._parse_rewrites('{"a": 1}', 3), [])

    def test_generate_rewrites_returns_list_on_success(self) -> None:
        settings = get_settings()

        async def _fake_invoke(_model, _prompt):
            return '["改写A", "改写B", "改写C"]', {}

        with mock.patch.object(
            multi_query.model_factory, "create_model", return_value=object()
        ), mock.patch.object(
            multi_query.model_factory, "invoke_text", side_effect=_fake_invoke
        ):
            result = multi_query.generate_rewrites("原问题", 3, settings)
        self.assertEqual(result, ["改写A", "改写B", "改写C"])

    def test_generate_rewrites_returns_empty_on_failure(self) -> None:
        settings = get_settings()
        with mock.patch.object(
            multi_query.model_factory, "create_model", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(multi_query.generate_rewrites("原问题", 3, settings), [])

    def test_generate_rewrites_filters_out_original_and_blank(self) -> None:
        settings = get_settings()

        async def _fake_invoke(_model, _prompt):
            return '["原问题", "", "  ", "改写B"]', {}

        with mock.patch.object(
            multi_query.model_factory, "create_model", return_value=object()
        ), mock.patch.object(
            multi_query.model_factory, "invoke_text", side_effect=_fake_invoke
        ):
            result = multi_query.generate_rewrites("原问题", 3, settings)
        self.assertEqual(result, ["改写B"])

    def test_rrf_fuse_weighted_accumulates_across_paths(self) -> None:
        # 原 query(权重1.0) + 改写(权重0.5)：同一块多路命中 rrf_score 叠加。
        dense0 = [{"id": "a", "score": 0.9}, {"id": "b", "score": 0.8}]
        sparse0 = [{"id": "a", "score": 0.7}]
        dense1 = [{"id": "b", "score": 0.85}, {"id": "c", "score": 0.6}]
        sparse1 = [{"id": "c", "score": 0.5}]
        fused = multi_query.rrf_fuse_weighted(
            [(dense0, sparse0, 1.0), (dense1, sparse1, 0.5)], base_k=60
        )
        # a: 原 dense1 + 原 sparse1 = 1/61 + 1/61
        # b: 原 dense2 + 改写 dense1 = 1/62 + 1/121
        # c: 改写 dense2 + 改写 sparse1 = 1/122 + 1/121
        self.assertEqual([r["id"] for r in fused], ["a", "b", "c"])
        self.assertAlmostEqual(fused[0]["rrf_score"], 1 / 61 + 1 / 61, places=6)

    def test_rrf_fuse_weighted_single_path_matches_rrf(self) -> None:
        dense = [{"id": "a", "score": 0.9}]
        sparse = [{"id": "a", "score": 0.7}]
        fused = multi_query.rrf_fuse_weighted([(dense, sparse, 1.0)], base_k=60)
        self.assertEqual(len(fused), 1)
        self.assertAlmostEqual(fused[0]["rrf_score"], 1 / 61 + 1 / 61, places=6)


if __name__ == "__main__":
    unittest.main()
