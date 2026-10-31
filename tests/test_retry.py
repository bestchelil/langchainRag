"""重试与熔断器单元测试。"""

import time
import unittest

from backend.app.core.retry import CircuitBreaker, llm_retry


class CircuitBreakerTest(unittest.TestCase):
    def test_stays_closed_after_success(self) -> None:
        breaker = CircuitBreaker(failure_threshold=2)

        @breaker
        def ok() -> str:
            return "ok"

        self.assertEqual(ok(), "ok")
        self.assertFalse(breaker.is_open)

    def test_opens_after_threshold_failures(self) -> None:
        breaker = CircuitBreaker(failure_threshold=2)

        @breaker
        def fail() -> None:
            raise ValueError("boom")

        for _ in range(2):
            with self.assertRaises(ValueError):
                fail()
        self.assertTrue(breaker.is_open)

    def test_open_circuit_rejects_without_calling(self) -> None:
        breaker = CircuitBreaker(failure_threshold=1, cooldown=60.0)

        @breaker
        def fail() -> None:
            raise ValueError("boom")

        with self.assertRaises(ValueError):
            fail()
        self.assertTrue(breaker.is_open)

        called: list[int] = []

        @breaker
        def ok() -> str:
            called.append(1)
            return "ok"

        with self.assertRaises(ConnectionError):
            ok()
        self.assertEqual(called, [])

    def test_half_open_recovers_after_success(self) -> None:
        breaker = CircuitBreaker(failure_threshold=1, cooldown=30.0)

        @breaker
        def fail() -> None:
            raise ValueError("boom")

        with self.assertRaises(ValueError):
            fail()
        self.assertTrue(breaker.is_open)

        # 模拟冷却期结束：把打开时间拨回 cooldown 之前，进入半开状态。
        breaker._opened_at = time.monotonic() - 31.0
        self.assertFalse(breaker.is_open)

        @breaker
        def ok() -> str:
            return "ok"

        self.assertEqual(ok(), "ok")
        self.assertFalse(breaker.is_open)  # 一次成功即可关闭熔断器


class LLMRetryTest(unittest.TestCase):
    def test_retries_then_reraises(self) -> None:
        calls: list[int] = []

        @llm_retry()
        def flaky() -> None:
            calls.append(1)
            raise ConnectionError("down")

        with self.assertRaises(ConnectionError):
            flaky()
        self.assertEqual(len(calls), 3)  # 初次调用 + 2 次重试

    def test_no_retry_on_non_network_error(self) -> None:
        calls: list[int] = []

        @llm_retry()
        def bad() -> None:
            calls.append(1)
            raise ValueError("bad input")

        with self.assertRaises(ValueError):
            bad()
        self.assertEqual(len(calls), 1)  # ValueError 不在重试类型里，不重试


if __name__ == "__main__":
    unittest.main()
