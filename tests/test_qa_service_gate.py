"""qa_service 澄清门控接入单测：验证 clarify→clarification、answer→generated、关闭→gate_action=None。"""

import asyncio
import types
import unittest
from unittest import mock

from backend.app.config import get_settings
from backend.app.services import qa_service
from backend.app.services.query_gate import GateDecision


def _settings(gate_enabled: bool):
    return get_settings().model_copy(update={"retrieval_gate_enabled": gate_enabled})


def _fake_result() -> mock.MagicMock:
    r = mock.MagicMock()
    r.sources = [{
        "document_id": "d", "seq": 0, "parent_seq": 0, "content": "块内容",
        "dense_score": 1.0, "dense_rank": 1, "sparse_score": 1.0, "sparse_rank": 2,
        "rrf_score": 0.05, "rank": 1,
    }]
    r.context_blocks = [types.SimpleNamespace(
        document_id="d", parent_seq=0, filename="f.pdf", topic="t", content="父块内容",
        truncated=False, hit_child_seqs=[0], block_type=None, page=1,
        bbox=None, anchor_id=None, source_metadata=None,
    )]
    r.context_chars = 100
    r.budget_chars = 4000
    return r


class QaServiceGateTest(unittest.TestCase):
    def test_clarify_returns_clarification_status(self) -> None:
        with mock.patch.object(qa_service, "hybrid_retrieve", return_value=_fake_result()), \
             mock.patch.object(qa_service.query_gate, "evaluate_gate",
                               return_value=GateDecision("clarify", False, "有歧义", "llm")), \
             mock.patch.object(qa_service.query_gate, "generate_clarifications",
                               return_value=["方向A", "方向B"]):
            r = asyncio.run(qa_service.ask_question(
                "q", session=object(), settings=_settings(True)
            ))
        self.assertEqual(r["status"], "clarification")
        self.assertEqual(r["clarifications"], ["方向A", "方向B"])
        self.assertEqual(r["gate_action"], "clarify")
        self.assertEqual(r["gate_reason"], "有歧义")

    def test_answer_branch_keeps_generation(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return "生成的答案", {}

        with mock.patch.object(qa_service, "hybrid_retrieve", return_value=_fake_result()), \
             mock.patch.object(qa_service.query_gate, "evaluate_gate",
                               return_value=GateDecision("answer", True, "明确", "llm")), \
             mock.patch.object(qa_service, "create_model", return_value=object()), \
             mock.patch.object(qa_service, "invoke_text", side_effect=_fake_invoke):
            r = asyncio.run(qa_service.ask_question(
                "q", session=object(), settings=_settings(True)
            ))
        self.assertEqual(r["status"], "generated")
        self.assertEqual(r["clarifications"], [])
        self.assertEqual(r["gate_action"], "answer")
        self.assertEqual(r["answer"], "生成的答案")

    def test_gate_disabled_sets_none_gate_action(self) -> None:
        async def _fake_invoke(_model, _prompt):
            return "生成的答案", {}

        with mock.patch.object(qa_service, "hybrid_retrieve", return_value=_fake_result()), \
             mock.patch.object(qa_service, "create_model", return_value=object()), \
             mock.patch.object(qa_service, "invoke_text", side_effect=_fake_invoke):
            r = asyncio.run(qa_service.ask_question(
                "q", session=object(), settings=_settings(False)
            ))
        self.assertEqual(r["status"], "generated")
        self.assertEqual(r["gate_action"], None)
        self.assertEqual(r["clarifications"], [])


if __name__ == "__main__":
    unittest.main()
