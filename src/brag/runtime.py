"""공통 실행 정책: 문항당 60초, 네트워크·5xx 오류에 한해 최대 1회 재시도.

역할 C는 LLM 클라이언트에서 `call_with_retry`를 써야 한다.
재시도도 같은 60초 안에서 이뤄지며, 모든 시도가 LLMCall로 기록돼야 한다.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

TIMEOUT_S = 60.0
MAX_RETRIES = 1


class Deadline:
    def __init__(self, seconds: float = TIMEOUT_S) -> None:
        self.start = time.perf_counter()
        self.seconds = seconds

    def remaining(self) -> float:
        return self.seconds - (time.perf_counter() - self.start)

    def expired(self) -> bool:
        return self.remaining() <= 0


def is_retryable(exc: BaseException) -> bool:
    """네트워크 오류 또는 HTTP 5xx만 재시도. SDK마다 예외 형태가 달라 보수적으로 판정."""
    if isinstance(exc, ConnectionError | TimeoutError):
        return True
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if isinstance(status, int) and 500 <= status < 600:
        return True
    name = type(exc).__name__.lower()
    return any(k in name for k in ("connection", "network", "internalserver", "overloaded"))


def call_with_retry(
    fn: Callable[[float], T],
    deadline: Deadline,
    max_retries: int = MAX_RETRIES,
    on_attempt_error: Callable[[int, BaseException], None] | None = None,
) -> tuple[T, int]:
    """fn(남은초)를 실행. (결과, 재시도횟수) 반환. 실패한 시도는 on_attempt_error로 기록."""
    attempt = 0
    while True:
        if deadline.expired():
            raise TimeoutError("deadline exceeded")
        try:
            return fn(deadline.remaining()), attempt
        except Exception as exc:  # noqa: BLE001
            if on_attempt_error:
                on_attempt_error(attempt, exc)
            if attempt >= max_retries or not is_retryable(exc):
                raise
            attempt += 1
