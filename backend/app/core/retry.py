"""LLM 调用的重试与熔断：提升对网络抖动与第三方服务故障的鲁棒性。"""

import time
from collections.abc import Callable
from typing import ParamSpec, TypeVar

import tenacity

P = ParamSpec("P")
T = TypeVar("T")


def llm_retry() -> Callable[[Callable[P, T]], Callable[P, T]]:
    """指数退避重试装饰器：仅对超时/连接类错误重试，最多 3 次，错误最终仍上抛。"""
    return tenacity.retry(
        stop=tenacity.stop_after_attempt(3),
        wait=tenacity.wait_exponential(multiplier=1, min=1, max=10),
        retry=tenacity.retry_if_exception_type((TimeoutError, ConnectionError)),
        reraise=True,
    )


class CircuitBreaker:
    """简单熔断器：连续失败达到阈值后打开，冷却期过后半开试探。

    状态机：
        closed     —— 连续失败 >= failure_threshold 后打开
        open       —— 冷却期 cooldown 过后进入半开
        half-open  —— 成功则回到 closed；失败则重新打开
    """

    def __init__(self, failure_threshold: int = 5, cooldown: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown = cooldown
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        """熔断器是否处于打开（拒绝调用）状态。"""
        if self._opened_at is None:
            return False
        # 冷却期过后自动半开，允许一次试探请求。
        return time.monotonic() - self._opened_at < self.cooldown

    def record_success(self) -> None:
        """记录一次成功，重置熔断状态。"""
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        """记录一次失败，达到阈值则打开熔断器。"""
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._opened_at = time.monotonic()

    def __call__(self, fn: Callable[P, T]) -> Callable[P, T]:
        """把函数包装进熔断保护：打开状态下直接拒绝，不真正调用。"""

        def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            if self.is_open:
                raise ConnectionError("熔断器打开中，暂时拒绝调用")
            try:
                result = fn(*args, **kwargs)
            except Exception:
                self.record_failure()
                raise
            self.record_success()
            return result

        return wrapped
