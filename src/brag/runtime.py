"""공통 실행 정책: 문항당 60초, 네트워크·5xx 오류에 한해 최대 1회 재시도.

역할 C는 LLM 클라이언트에서 `call_with_retry`를 써야 한다.
재시도도 같은 60초 안에서 이뤄지며, 모든 시도가 LLMCall로 기록돼야 한다.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

T = TypeVar("T")

TIMEOUT_S = 60.0
MAX_RETRIES = 1
# 남은 시간이 이 값 미만이면 재시도하지 않는다. 그 안에 끝날 수 없는 호출을 또 보내 시간·토큰만 쓰는 것을 막는다
# (생성 호출은 보통 수 초~수십 초). 0 이하로 두면 예전처럼 남은 시간이 있기만 하면 재시도한다.
RETRY_MIN_REMAINING_S = 3.0


class DeadlineExceeded(TimeoutError):
    """요청의 절대 시간 한도를 넘겼다(단계 경계의 협력적 취소). TimeoutError 의 하위 클래스라 기존 처리와 같게 시간 초과로 본다."""


class Deadline:
    """요청 단위 절대 시간 한도. 모든 하위 단계가 같은 객체를 공유한다.

    start 를 주면(요청 수신 시각의 perf_counter) 큐 대기·핸들러 시간도 한도에 들어간다.
    그 밖에 요청 단위 진단 기록(단계별 소요·호출 기록·진행 중 호출)을 가진다 — 한도 판단에는 쓰지 않는다.
    경과 시간은 monotonic(perf_counter) 이다.
    """

    def __init__(self, seconds: float = TIMEOUT_S, start: float | None = None) -> None:
        self.start = time.perf_counter() if start is None else start
        self.seconds = seconds
        self._lock = threading.Lock()
        self.calls: list[
            Any
        ] = []  # 끝난 LLMCall(성공·실패) — 시간 초과 응답에서도 알려진 호출을 잃지 않게
        self.inflight: dict[int, tuple[str, float]] = {}  # 진행 중 호출: 토큰 사용량을 아직 모른다
        self.stages: dict[str, float] = {}  # 단계 → 누적 ms
        self.stage: str | None = None  # 지금 진행 중인 단계
        # 요청 단위 호출 정책(RagPipeline.answer 가 설정값으로 채운다). 임베딩 등 시그니처에 설정이 없는 하위 모듈이 읽는다
        self.retry_min_remaining_s: float = RETRY_MIN_REMAINING_S
        self.max_retries: int = MAX_RETRIES
        self.embed_call_timeout_s: float | None = None  # None 이면 모듈 기본값
        self.embed = {
            "calls": 0,
            "failed": 0,
            "retries": 0,
            "inflight": 0,
        }  # 질문 임베딩 호출 기록(진단)
        self._stage_t0 = 0.0
        self._next_token = 0

    def remaining(self) -> float:
        return self.seconds - (time.perf_counter() - self.start)

    def elapsed(self) -> float:
        return time.perf_counter() - self.start

    def expired(self) -> bool:
        return self.remaining() <= 0

    def check(self, stage: str = "") -> None:
        """단계 경계에서 부른다. 한도를 넘었으면 DeadlineExceeded(작업이 더 진행되지 않게 협력적으로 멈춘다)."""
        if self.expired():
            raise DeadlineExceeded(f"deadline exceeded{f' before {stage}' if stage else ''}")

    # ───── 단계별 소요(진단) ─────
    def begin(self, stage: str) -> None:
        """이전 단계를 끝내고 stage 를 시작한다."""
        now = time.perf_counter()
        with self._lock:
            self._close(now)
            self.stage, self._stage_t0 = stage, now

    def end(self) -> None:
        with self._lock:
            self._close(time.perf_counter())
            self.stage = None

    def _close(self, now: float) -> None:
        if self.stage is not None:
            self.stages[self.stage] = (
                self.stages.get(self.stage, 0.0) + (now - self._stage_t0) * 1000
            )

    # ───── 호출 기록(진단) ─────
    def begin_call(self, purpose: str) -> int:
        with self._lock:
            self._next_token += 1
            self.inflight[self._next_token] = (purpose, time.perf_counter())
            return self._next_token

    def end_call(self, token: int) -> None:
        with self._lock:
            self.inflight.pop(token, None)

    def record_call(self, call: Any) -> None:
        with self._lock:
            self.calls.append(call)

    def finish_call(self, token: int, call: Any) -> None:
        """진행 중 표시를 지우고 끝난 호출을 기록한다 — 한 번의 잠금으로 해서, 그 사이에 snapshot 을 떠도 호출이 사라지지 않는다."""
        with self._lock:
            self.inflight.pop(token, None)
            self.calls.append(call)

    def embed_begin(self) -> None:
        with self._lock:
            self.embed["inflight"] += 1

    def embed_end(self, attempt: int, ok: bool) -> None:
        """임베딩 시도 1회가 끝남(attempt: 0=첫 시도). 한 번의 잠금으로 진행 중 수를 줄이고 기록한다."""
        with self._lock:
            self.embed["inflight"] -= 1
            self.embed["calls"] += 1
            self.embed["failed"] += 0 if ok else 1
            self.embed["retries"] += 1 if attempt > 0 else 0

    def snapshot(self) -> dict[str, Any]:
        """지금까지의 진단 기록(복사본). 질문·답변 원문은 담지 않는다."""
        with self._lock:
            stages = dict(self.stages)
            if self.stage is not None:  # 진행 중 단계의 지금까지 시간도 보인다
                stages[self.stage] = (
                    stages.get(self.stage, 0.0) + (time.perf_counter() - self._stage_t0) * 1000
                )
            return {
                "stages_ms": {k: round(v, 1) for k, v in stages.items()},
                "stage_in_progress": self.stage,
                "calls": list(self.calls),
                "embedding": dict(self.embed),
                "inflight": [
                    (p, round((time.perf_counter() - t) * 1000, 1))
                    for p, t in self.inflight.values()
                ],
            }


# 요청 컨텍스트의 Deadline — 검색기·리랭커처럼 시그니처에 Deadline 이 없는 하위 모듈이 읽는다
_CURRENT: contextvars.ContextVar[Deadline | None] = contextvars.ContextVar(
    "brag_deadline", default=None
)


def current_deadline() -> Deadline | None:
    return _CURRENT.get()


@contextmanager
def bind_deadline(deadline: Deadline | None) -> Iterator[Deadline | None]:
    token = _CURRENT.set(deadline)
    try:
        yield deadline
    finally:
        _CURRENT.reset(token)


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
    min_retry_remaining_s: float = RETRY_MIN_REMAINING_S,
) -> tuple[T, int]:
    """fn(남은초)를 실행. (결과, 재시도횟수) 반환. 실패한 시도는 on_attempt_error로 기록.

    재시도는 재시도 가능한 오류이고, 횟수가 남았고, 남은 시간이 min_retry_remaining_s 이상일 때만 한다.
    """
    attempt = 0
    while True:
        if deadline.expired():
            raise TimeoutError("deadline exceeded")
        try:
            return fn(deadline.remaining()), attempt
        except Exception as exc:  # noqa: BLE001
            if on_attempt_error:
                on_attempt_error(attempt, exc)
            if (
                attempt >= max_retries
                or not is_retryable(exc)
                or deadline.remaining() < min_retry_remaining_s
            ):
                raise
            attempt += 1
