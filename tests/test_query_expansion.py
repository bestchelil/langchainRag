"""query_expansion 纯函数与回退单测（不碰真实 LLM、不碰 Milvus/MySQL）。"""

import unittest
from unittest import mock

from backend.app.config import get_settings
from backend.app.services import query_expansion


class QueryExpansionTest(unittest.TestCase):
    def test_parse_identifiers_plain_array(self) -> None:
        self.assertEqual(query_expansion._parse_identifiers('["a", "b"]'), ["a", "b"])

    def test_parse_identifiers_markdown_fence(self) -> None:
        self.assertEqual(
            query_expansion._parse_identifiers('```json\n["lv_tick_inc"]\n```'),
            ["lv_tick_inc"],
        )

    def test_parse_identifiers_rejects_non_array_and_empty(self) -> None:
        self.assertEqual(query_expansion._parse_identifiers("[]"), [])
        self.assertEqual(query_expansion._parse_identifiers(""), [])
        self.assertEqual(query_expansion._parse_identifiers("不是 JSON"), [])
        self.assertEqual(query_expansion._parse_identifiers('{"a": 1}'), [])

    def test_expand_returns_original_on_model_failure(self) -> None:
        settings = get_settings()
        with mock.patch.object(
            query_expansion.model_factory, "create_model", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(
                query_expansion.expand_query_identifiers("问题A", settings), "问题A"
            )

    def test_expand_appends_identifiers(self) -> None:
        settings = get_settings()

        async def _fake_invoke(_model, _prompt):
            return '["lv_tick_inc", "HAL_TIM_PeriodElapsedCallback"]', {}

        with mock.patch.object(
            query_expansion.model_factory, "create_model", return_value=object()
        ), mock.patch.object(
            query_expansion.model_factory, "invoke_text", side_effect=_fake_invoke
        ):
            result = query_expansion.expand_query_identifiers("如何驱动心跳？", settings)
        self.assertEqual(result, "如何驱动心跳？ lv_tick_inc HAL_TIM_PeriodElapsedCallback")

    def test_expand_returns_original_when_identifiers_empty(self) -> None:
        settings = get_settings()

        async def _fake_invoke(_model, _prompt):
            return "[]", {}

        with mock.patch.object(
            query_expansion.model_factory, "create_model", return_value=object()
        ), mock.patch.object(
            query_expansion.model_factory, "invoke_text", side_effect=_fake_invoke
        ):
            self.assertEqual(query_expansion.expand_query_identifiers("问题B", settings), "问题B")


if __name__ == "__main__":
    unittest.main()
