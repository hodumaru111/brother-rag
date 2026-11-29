"""문항별 사용량 귀속(scope)·타임아웃 격리·비용 원장 대조. API 호출 0.

문제(FINAL_EXPERIMENT_READINESS §7 에서 확인한 한계):
1. 서버 모드 시간 초과(`answer_with_timeout`)는 새 TIMEOUT 결과를 만들어 그 문항의 호출 기록(llm_calls)을 잃는다.
2. 버려진 작업 스레드는 계속 돌며, 하네스 공용 임베딩 원장(`ledger`)에 **다음 문항 도중** 기록을 덧붙여 다른 문항 기록에 섞인다.

해결(파이프라인 수정 없이 하네스 안에서):
- **scope**: 문항 하나 = scope 하나(`arm/set/rN/qid`). 작업 스레드가 시작할 때 thread-local 로 scope 를 건다(파이프라인은 작업 스레드 하나에서만 돌고
  내부에서 스레드를 더 만들지 않음 — 시험으로 고정). 비용 가드(`budget_guard`)가 모든 호출(chat·judge·embedding)을 현재 scope 와 함께 원장에 남긴다.
- **ScopedLedger**: 임베딩 계량기가 `append` 하는 곳. 현재 스레드의 scope 로 분류하고, scope 가 이미 **닫혔으면**(문항 기록이 쓰인 뒤) 그 문항 기록에 넣지
  않고 `late` 로만 보존한다(다음 문항 기록을 바꾸지 못한다).
- **run_scoped**: `answer_with_timeout` 과 같은 규칙(상태·예외 매핑·지연 판정)으로 실행하되 scope 를 걸고, 취소할 수 없는 작업 스레드의 `Future` 를 돌려준다.
- **drain**: 시간 초과 뒤 작업 스레드가 끝나기를 제한 시간(기본 120초) 동안 기다린다 — 끝나면 settled(늦은 호출까지 원장에 확정). 끝나지 않으면
  취소가 불가능하므로 **실행을 안전하게 중단**(`UnsettledTimeout`)한다. 시간 초과 문항의 사용량은 '관측된 하한'이며 확정 사용량이 아니다(UNKNOWN 표시).
- **원장 대조**(`reconcile_usage`): 호출별 원장(start/end 이벤트)을 scope 별로 합산해 총합과의 관계를 검사한다. end 가 없는 start(진행 중 끊김)는
  사용량 UNKNOWN 으로 세고 추정하지 않는다.
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

from brag.pipeline import RagPipeline
from brag.runtime import Deadline
from brag.schemas import LLMCall, PipelineResult, Status

from .scope_ctx import UNSCOPED, current_scope, scope_context

DRAIN_DEFAULT_S = 120.0  # 시간 초과 뒤 작업 스레드가 끝나기를 기다리는 제한(초)
__all__ = [
    "DRAIN_DEFAULT_S",
    "UNSCOPED",
    "ScopedLedger",
    "UnsettledTimeout",
    "current_scope",
    "scope_context",
]


class UnsettledTimeout(RuntimeError):
    """시간 초과한 작업 스레드가 제한 시간 안에 끝나지 않았다 — 취소할 수 없어 늦은 호출·비용이 확정되지 않았으므로 실행을 중단한다."""


class ScopedLedger:
    """임베딩 계량기(`embedding_meter`)가 LLMCall 을 append 하는 원장. 현재 스레드의 scope 별로 나눠 담고, 닫힌 scope 의 늦은 호출은 late 로만 보존한다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: dict[str, list[LLMCall]] = defaultdict(list)
        self.late: dict[str, list[LLMCall]] = defaultdict(list)
        self._closed: set[str] = set()

    def append(self, call: LLMCall) -> None:
        scope = current_scope()
        with self._lock:
            (self.late if scope in self._closed else self.calls)[scope].append(call)

    def close(self, scope: str) -> list[LLMCall]:
        """문항 기록을 쓰기 직전에 호출: 그 시점까지의 호출을 돌려주고 이후 호출은 late 로 보낸다."""
        with self._lock:
            self._closed.add(scope)
            return list(self.calls.pop(scope, []))

    def late_calls(self, scope: str) -> list[LLMCall]:
        with self._lock:
            return list(self.late.get(scope, []))


def run_scoped(
    pipeline: Any,
    question: str,
    timeout_s: float,
    trace: dict | None,
    scope: str,
) -> tuple[PipelineResult, float, Future]:
    """`answer_with_timeout` 과 같은 규칙으로 문항 1개를 실행하되 작업 스레드에 scope 를 건다. (결과, 지연 ms, Future).

    예외를 밖으로 던지지 않는다(BudgetAbort 같은 BaseException 은 의도적으로 올라간다). 시간 초과 시 Future 는 아직 실행 중일 수 있다.
    """
    t0 = time.perf_counter()
    deadline = Deadline(timeout_s)
    ex = ThreadPoolExecutor(max_workers=1)

    def work() -> PipelineResult:
        with scope_context(scope):
            if trace is not None and isinstance(pipeline, RagPipeline):
                return pipeline.answer(question, deadline, trace)
            return pipeline.answer(question, deadline)

    fut = ex.submit(work)
    try:
        result = fut.result(timeout=timeout_s)
    except FutureTimeout:
        result = PipelineResult(
            status=Status.TIMEOUT, error_stage="runner", error_message=f">{timeout_s}s"
        )
    except NotImplementedError as e:
        result = PipelineResult(
            status=Status.RETRIEVAL_ERROR, error_stage="not_implemented", error_message=str(e)
        )
    except Exception as e:  # noqa: BLE001
        result = PipelineResult(
            status=Status.GENERATION_ERROR,
            error_stage="runner",
            error_message=f"{type(e).__name__}: {e}",
        )
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    latency_ms = (time.perf_counter() - t0) * 1000
    if latency_ms > timeout_s * 1000 and result.status != Status.TIMEOUT:
        result.status = Status.TIMEOUT
    return result, latency_ms, fut


def drain(fut: Future, wait_s: float) -> bool:
    """버려진 작업 스레드가 wait_s 안에 끝나는가(끝났으면 늦은 호출·비용이 원장에 확정됨). 끝나지 않으면 False."""
    try:
        fut.result(timeout=wait_s)
    except FutureTimeout:
        return False
    except Exception:  # noqa: BLE001  (작업이 예외로 끝나도 '끝난 것'이다)
        pass
    return True


# ───────────── 원장 대조 ─────────────
def read_ledger(path: Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def usage_by_scope(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """원장 이벤트(start/end)를 scope 별로 합산한다. end 없는 start 는 unknown_calls 로 센다(비용은 추정하지 않는다)."""
    out: dict[str, dict[str, Any]] = {}
    ends = {r["id"]: r for r in rows if r.get("event") == "end"}
    for r in rows:
        if r.get("event") != "start":
            continue
        s = out.setdefault(
            r.get("scope", UNSCOPED),
            {
                "calls": {"chat": 0, "judge": 0, "embedding": 0},
                "tokens_in": 0,
                "tokens_out": 0,
                "tokens_emb": 0,
                "failed_calls": 0,
                "cost_usd": 0.0,
                "unknown_calls": 0,
            },
        )
        s["calls"][r["kind"]] += 1
        e = ends.get(r["id"])
        if e is None:
            s["unknown_calls"] += 1
            continue
        if e.get(
            "error"
        ):  # 실패한 호출 — 제공사가 이미 처리했을 수 있어 사용량 UNKNOWN(비용 0 으로 세지만 failed 로 표시)
            s["failed_calls"] += 1
            continue
        s["tokens_in"] += e.get("in", 0)
        s["tokens_out"] += e.get("out", 0)
        s["tokens_emb"] += e.get("tokens", 0) if r["kind"] == "embedding" else 0
        s["cost_usd"] += e.get("cost_usd", 0.0)
    return out


def reconcile_usage(
    rows: list[dict[str, Any]], state: dict[str, Any] | None = None
) -> dict[str, Any]:
    """scope 별 합산과 전체 총합의 관계. consistent 는 (1) 호출 수·비용이 scope 합 = 전체, (2) state 가 있으면 state 와 원장이 같다."""
    by = usage_by_scope(rows)
    total_calls = {"chat": 0, "judge": 0, "embedding": 0}
    cost = 0.0
    unknown = 0
    for s in by.values():
        for k in total_calls:
            total_calls[k] += s["calls"][k]
        cost += s["cost_usd"]
        unknown += s["unknown_calls"]
    starts = sum(1 for r in rows if r.get("event") == "start")
    ok = sum(total_calls.values()) == starts
    problems = [] if ok else ["scope 합 ≠ 전체 start 수"]
    if state is not None:
        if state.get("calls") != total_calls:
            problems.append(f"state.calls {state.get('calls')} ≠ 원장 {total_calls}")
        if abs(state.get("cost_usd", 0.0) - round(cost, 6)) > 1e-6:
            problems.append(f"state.cost_usd {state.get('cost_usd')} ≠ 원장 {round(cost, 6)}")
    return {
        "scopes": len(by),
        "calls": total_calls,
        "cost_usd": round(cost, 6),
        "unknown_usage_calls": unknown,
        "consistent": not problems,
        "problems": problems,
        "by_scope": by,
        "note": "unknown_usage_calls>0 이면 그만큼의 사용량은 UNKNOWN(추정하지 않음) — 시간 초과·중단 시점에 응답을 받지 못한 호출",
    }


def usage_for_record(rows: list[dict[str, Any]], scope: str) -> dict[str, Any]:
    """한 문항의 관측 사용량(원장 기준). unknown_calls>0 이면 하한(complete=False)이다."""
    # start 는 scope 로 고르고 end 는 id 로 이어 붙이므로 전부 넘긴다
    s = usage_by_scope([r for r in rows if r.get("event") == "end" or r.get("scope") == scope]).get(
        scope
    )
    if s is None:
        return {
            "scope": scope,
            "calls": {"chat": 0, "judge": 0, "embedding": 0},
            "cost_usd": 0.0,
            "unknown_calls": 0,
            "failed_calls": 0,
            "complete": True,
        }
    return {
        "scope": scope,
        "calls": s["calls"],
        "tokens_in": s["tokens_in"],
        "tokens_out": s["tokens_out"],
        "tokens_emb": s["tokens_emb"],
        "cost_usd": round(s["cost_usd"], 6),
        "unknown_calls": s["unknown_calls"],
        "failed_calls": s["failed_calls"],
        "complete": s["unknown_calls"] == 0,
    }
