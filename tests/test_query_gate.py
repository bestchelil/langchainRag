"""query_gate 纯函数、零成本门控信号与 LLM 兜底单测（不碰真实 LLM/Milvus/MySQL）。"""

import unittest
from unittest import mock

from backend.app.config import get_settings
from backend.app.services import query_gate


def _src(doc: str, dense_rank: int | None, sparse_rank: int | None, content: str = "块内容") -> dict:
    return {
        "document_id": doc,
        "content": content,
        "dense_rank": dense_rank,
        "sparse_rank": sparse_rank,
        "rrf_score": 0.03,
        "rank": 1,
    }


class ParseTest(unittest.TestCase):
    def test_parse_confident_plain(self) -> None:
        self.assertEqual(
            query_gate._parse_confident('{"confident": true, "reason": "ok"}'),
            {"confident": True, "reason": "ok"},
        )

    def test_parse_confident_markdown_fence(self) -> None:
        self.assertEqual(
            query_gate._parse_confident('```json\n{"confident":false}\n```')["confident"],
            False,
        )

    def test_parse_confident_rejects_bad(self) -> None:
        self.assertIsNone(query_gate._parse_confident("不是 JSON"))
        self.assertIsNone(query_gate._parse_confident('{"reason": "无 confident"}'))
        self.assertIsNone(query_gate._parse_confident(""))

    def test_parse_json_array(self) -> None:
        self.assertEqual(query_gate._parse_json_array('["a", "b"]'), ["a", "b"])
        self.assertEqual(query_gate._parse_json_array("[]"), [])
        self.assertEqual(query_gate._parse_json_array("不是 JSON"), [])


class ZeroCostSignalTest(unittest.TestCase):
    def test_dual_consensus_true_and_false(self) -> None:
        self.assertTrue(query_gate._dual_consensus([_src("d", 1, 1)]))
        self.assertFalse(query_gate._dual_consensus([_src("d", 1, 2)]))
        self.assertFalse(query_gate._dual_consensus([]))

    def test_doc_concentration(self) -> None:
        self.assertEqual(
            query_gate._doc_concentration([_src("a", 1, 1), _src("a", 2, 2)], 10), 1.0
        )
        # 4 块、2 文档 → 最频繁文档占比 0.5
        sources = [_src("a", 1, 1), _src("a", 2, 2), _src("b", 3, 3), _src("b", 4, 4)]
        self.assertEqual(query_gate._doc_concentration(sources, 10), 0.5)


class EvaluateGateZeroCostTest(unittest.TestCase):
    """零成本信号路径：不应触发任何 LLM 调用。"""

    def test_empty_sources_clarify(self) -> None:
        d = query_gate.evaluate_gate([], query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source), ("clarify", "empty"))

    def test_dual_consensus_answer_no_llm(self) -> None:
        with mock.patch.object(query_gate.model_factory, "create_model") as cm:
            d = query_gate.evaluate_gate(
                [_src("a", 1, 1)], query_text="q", settings=get_settings()
            )
        self.assertEqual((d.action, d.source), ("answer", "dual_consensus"))
        cm.assert_not_called()

    def test_dispersion_clarify_no_llm(self) -> None:
        sources = [
            _src("a", 1, 2), _src("b", 2, 1), _src("c", 3, 3),
            _src("d", 4, 4), _src("e", 5, 5),
        ]  # top1 非双路 rank1；5 文档分散 → 澄清
        with mock.patch.object(query_gate.model_factory, "create_model") as cm:
            d = query_gate.evaluate_gate(sources, query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source), ("clarify", "dispersion"))
        cm.assert_not_called()


class EvaluateGateLlmTest(unittest.TestCase):
    """中间地带：同文档聚集 + 非双路一致 → 调 LLM 兜底。"""

    def _middle_sources(self) -> list[dict]:
        # 全部同文档（conc=1.0）且 top1 非双路 rank1 → 进入 LLM 分支。
        return [_src("a", 1, 2), _src("a", 2, 3), _src("a", 3, 4)]

    def test_llm_confident_true_answer(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return '{"confident": true, "reason": "明确"}', {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            d = query_gate.evaluate_gate(self._middle_sources(), query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source, d.confident), ("answer", "llm", True))

    def test_llm_confident_false_clarify(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return '{"confident": false, "reason": "有歧义"}', {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            d = query_gate.evaluate_gate(self._middle_sources(), query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source, d.confident), ("clarify", "llm", False))

    def test_llm_failure_falls_back_to_answer(self) -> None:
        with mock.patch.object(
            query_gate.model_factory, "create_model", side_effect=RuntimeError("boom")
        ):
            d = query_gate.evaluate_gate(self._middle_sources(), query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source), ("answer", "llm_fallback"))

    def test_llm_unparseable_falls_back_to_answer(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return "不是 JSON", {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            d = query_gate.evaluate_gate(self._middle_sources(), query_text="q", settings=get_settings())
        self.assertEqual((d.action, d.source), ("answer", "llm_fallback"))


class GenerateClarificationsTest(unittest.TestCase):
    def test_generate_returns_options(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return '["修改 lv_port_disp_template", "修改 lv_port_indev_template"]', {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            opts = query_gate.generate_clarifications("q", [_src("a", 1, 2)], settings=get_settings())
        self.assertEqual(opts, ["修改 lv_port_disp_template", "修改 lv_port_indev_template"])

    def test_generate_failure_returns_empty(self) -> None:
        with mock.patch.object(
            query_gate.model_factory, "create_model", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(
                query_gate.generate_clarifications("q", [_src("a", 1, 2)], settings=get_settings()),
                [],
            )

    def test_generate_retries_on_empty_then_succeeds(self) -> None:
        calls = {"n": 0}

        async def _fake_invoke(_model, _prompt):
            calls["n"] += 1
            if calls["n"] == 1:
                return "", {}  # 空输出 → 解析为空 → 重试
            return '["方向A", "方向B"]', {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            opts = query_gate.generate_clarifications(
                "q", [_src("a", 1, 2)], settings=get_settings()
            )
        self.assertEqual(opts, ["方向A", "方向B"])
        self.assertEqual(calls["n"], 2)

    def test_generate_all_empty_returns_empty_after_retries(self) -> None:
        calls = {"n": 0}

        async def _fake_invoke(_model, _prompt):
            calls["n"] += 1
            return "不是 JSON", {}

        with mock.patch.object(query_gate.model_factory, "create_model", return_value=object()), \
             mock.patch.object(query_gate.model_factory, "invoke_text", side_effect=_fake_invoke):
            opts = query_gate.generate_clarifications(
                "q", [_src("a", 1, 2)], settings=get_settings(), retries=2
            )
        self.assertEqual(opts, [])
        self.assertEqual(calls["n"], 3)


if __name__ == "__main__":
    unittest.main()
