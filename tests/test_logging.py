"""结构化日志组件的单元测试。"""
import logging
import unittest

from backend.app.logging_config import JsonFormatter, setup_logging
from backend.app.middleware import RequestContextFilter, request_id_var


class JsonLoggingTest(unittest.TestCase):
    def test_json_formatter_emits_structured_fields(self) -> None:
        record = logging.LogRecord(
            name="test", level=logging.INFO, pathname=__file__, lineno=1,
            msg="hello %s", args=("world",), exc_info=None,
        )
        record.request_id = "abc123"
        record.method = "GET"
        output = JsonFormatter().format(record)
        self.assertIn('"msg": "hello world"', output)
        self.assertIn('"request_id": "abc123"', output)
        self.assertIn('"method": "GET"', output)

    def test_request_context_filter_sets_request_id(self) -> None:
        token = request_id_var.set("xyz")
        try:
            record = logging.LogRecord(
                name="t", level=logging.INFO, pathname=__file__, lineno=1,
                msg="m", args=(), exc_info=None,
            )
            self.assertTrue(RequestContextFilter().filter(record))
            self.assertEqual(record.request_id, "xyz")  # type: ignore[missing-attribute]
        finally:
            request_id_var.reset(token)

    def test_setup_logging_installs_json_handler(self) -> None:
        setup_logging(level=logging.INFO)
        root = logging.getLogger()
        self.assertTrue(root.handlers)
        self.assertIsInstance(root.handlers[0].formatter, JsonFormatter)


if __name__ == "__main__":
    unittest.main()
