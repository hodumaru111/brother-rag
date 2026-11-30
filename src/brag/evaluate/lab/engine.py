"""실행 엔진: 시작·진행·재시도·조기 중단·재개. 문항 완료 즉시 SQLite 에 저장한다.

하드닝 요약
- run 디렉터리는 원자적 `os.mkdir` 로 만들고 즉시 run 잠금을 잡아 생성 경합을 막는다(D-08).
- 문항 단위 예기치 못한 예외·응답 계약 위반·채점 예외는 ERROR 로 기록한다(고정 코드만 저장, D-02).
  SQLite/디스크 오류는 문항 오류가 아니라 시스템 오류로 run 을 안전하게 중단한다.
- 연속 오류 자동 중단(stopped_errors) run 은 명시적 승인 없이는 재개하지 않는다(D-03).
- 코드 fingerprint 가 달라진 상태의 재개는 기본 차단, 명시적 사유가 있어야만 허용하고 기록한다(D-07).
"""

from __future__ import annotations

import json
import re
import shutil
import signal
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .adapters.mock import MockAdapter
from .config import (
    ConfigError,
    LabConfig,
    StopConditions,
    find_repo_root,
    validate_config,
)
from .contracts import (
    Adapter,
    AdapterError,
    AdapterPermanentError,
    AdapterResponse,
    AdapterTimeout,
    ExamItem,
    GoldItem,
    Outcome,
    PublicQuestion,
    ResponseContractError,
    validate_response,
)
from .exam import build_exam, duplicate_questions, verify_unique_ids
from .fingerprint import current_code, git_state
from .grading import grade_failure, grade_response
from .paths import PathError, create_run_dir, run_dir_for
from .storage import (
    IntegrityError,
    LegacyRunError,
    LockedError,
    RunLock,
    Store,
    is_legacy_run,
    reconcile_checkpoint,
    verify_integrity,
    write_checkpoint,
)

STOP_FILE = "STOP"  # run 폴더에 이 파일이 생기면 안전하게 중단(Ctrl+C 와 동일)
_SAFE = re.compile(r"[^A-Za-z0-9_]")


class SystemRunError(Exception):
    """SQLite/디스크 등 시스템 수준 오류: 문항 오류가 아니므로 run 을 중단한다."""


class ResumePolicyError(Exception):
    """재개 정책 위반(명시적 승인 필요)."""


class CodeChangeError(IntegrityError):
    """Lab 코드 fingerprint 가 run 시작 시점과 다름."""


def make_adapter(cfg: LabConfig) -> Adapter:
    if cfg.adapter == "mock":
        return MockAdapter(cfg.mock, cfg.seed)
    raise ConfigError("미지원 adapter")


@dataclass
class RunResult:
    run_id: str
    out_dir: Path
    status: str  # completed | interrupted | stopped_early | stopped_errors
    reason: str | None
    processed_now: int


class Progress:
    """터미널 진행 표시(웹 대시보드는 Phase 5)."""

    def __init__(self, emit: Callable[[str], None]):
        self.emit = emit

    def header(self, run_id: str, planned: int, done: int) -> None:
        self.emit(f"[run {run_id}] 계획 {planned}문항, 기완료 {done}, 실제 API 호출 0(Mock)")

    def item(self, store: Store, key: tuple[int, str], grade, t0: float) -> None:
        c = store.counts()
        done = sum(c.values())
        planned = store.total_planned()
        t = store.totals()
        self.emit(
            f"[{done}/{planned} {100 * done // planned:3d}%] r{key[0]} {key[1]} "
            f"{grade.outcome.value}{'/' + grade.error_type.value if grade.error_type else ''} | "
            f"정답 {c['CORRECT']} 부분 {c['PARTIAL']} 오답 {c['WRONG']} 검수 {c['REVIEW_REQUIRED']} "
            f"오류 {c['ERROR']} 시간초과 {c['TIMEOUT']} | 경과 {time.monotonic() - t0:.1f}s | "
            f"API호출 {t['real_api_calls']}"
        )


def _call(
    adapter: Adapter, q: PublicQuestion, cfg: LabConfig
) -> tuple[AdapterResponse | None, list[dict], str, str]:
    """(응답|None, 시도 기록, 실패 종류, 실패 메모). 재시도는 일시 오류만, 최대 cfg.max_retries.

    저장되는 오류 문자열은 고정 코드(또는 예외 클래스명)뿐이다: 메시지에 비밀이 섞여도 기록되지 않는다.
    KeyboardInterrupt/SystemExit 는 `except Exception` 에 잡히지 않아 그대로 전파된다.
    """
    attempts: list[dict] = []
    attempt = 0
    while True:
        try:
            r = adapter.answer(q, attempt)
        except AdapterError:
            attempts.append(
                {"attempt": attempt, "status": "transient_error", "error": "transient_error"}
            )
            if attempt < cfg.max_retries:
                attempt += 1
                continue
            return None, attempts, "error", "transient_error_exhausted"
        except AdapterPermanentError:
            attempts.append(
                {"attempt": attempt, "status": "permanent_error", "error": "permanent_error"}
            )
            return None, attempts, "error", "permanent_error"
        except AdapterTimeout:
            attempts.append({"attempt": attempt, "status": "timeout", "error": "timeout"})
            if cfg.retry_on_timeout and attempt < cfg.max_retries:
                attempt += 1
                continue
            return None, attempts, "timeout", "timeout"
        except Exception as e:  # noqa: BLE001 - 문항 단위 격리: 어떤 일반 예외도 ERROR 로 기록
            name = _SAFE.sub("_", type(e).__name__)[:60]
            attempts.append({"attempt": attempt, "status": "unexpected_error", "error": name})
            return None, attempts, "error", "unexpected_error"
        try:
            validate_response(r, getattr(adapter, "is_mock", False))
        except ResponseContractError as e:
            attempts.append({"attempt": attempt, "status": "invalid_response", "error": str(e)})
            return None, attempts, "error", f"invalid_response:{e}"
        attempts.append(
            {
                "attempt": attempt,
                "status": "ok",
                "real_api_calls": r.real_api_calls,
                "real_input_tokens": r.real_input_tokens,
                "real_output_tokens": r.real_output_tokens,
                "synthetic_tokens": r.synthetic_tokens,
            }
        )
        return r, attempts, "", ""


def _load(
    cfg: LabConfig, frozen_provider=None
) -> tuple[dict[int, list[ExamItem]], dict[int, list[GoldItem]]]:
    exams, golds = {}, {}
    for r in range(cfg.repeat):
        if frozen_provider is None:
            exams[r], golds[r] = build_exam(cfg, r)
        else:
            supplied = frozen_provider.supply(cfg, r)
            exams[r], golds[r] = list(supplied.items), list(supplied.gold)
        verify_unique_ids(exams[r])
        dup = duplicate_questions(exams[r])
        if dup:
            raise ConfigError(f"라운드 {r} 문항 중복: {dup[:3]}")
    return exams, golds


def run_active(out: Path) -> bool:
    """다른 프로세스가 이 run 을 실행 중인가(잠금 보유 여부). 강제 종료된 run 과 구분한다."""
    lock_path = out / "run.lock"
    if not lock_path.exists():
        return False
    lock = RunLock(lock_path)
    try:
        lock.acquire()
    except LockedError:
        return True
    lock.release()
    return False


def start_run(
    cfg: LabConfig,
    stop: StopConditions | None = None,
    adapter: Adapter | None = None,
    emit: Callable[[str], None] = print,
    repo_root: Path | None = None,
    base_dir: str | Path | None = None,
    frozen_provider=None,
) -> RunResult:
    """새 run. base_dir=None 이면 현재 worktree 의 runs/evaluation_lab (CLI 와 동일)."""
    root = repo_root or find_repo_root()
    stop = stop or StopConditions()
    validate_config(cfg)
    stop.validate()
    if frozen_provider is not None:
        from .frozen_provider import FrozenExamProvider

        if not isinstance(frozen_provider, FrozenExamProvider):
            raise ConfigError("unsupported_frozen_provider")
        frozen_provider.check_config(cfg)
        if adapter is not None and not getattr(adapter, "is_mock", False):
            raise ConfigError("frozen_fixture_requires_mock")
    try:
        out = create_run_dir(root, base_dir, cfg.run_id)  # 검증 → 원자적 mkdir → 재검증
    except FileExistsError as e:
        raise ConfigError(
            f"이미 존재하는 run 입니다(덮어쓰지 않음). resume 을 사용하세요: {cfg.run_id}"
        ) from e
    except PathError as e:
        raise ConfigError(str(e)) from e
    lock = RunLock(out / "run.lock")
    try:
        lock.acquire()
        adapter = adapter or make_adapter(cfg)
        exams, golds = _load(cfg) if frozen_provider is None else _load(cfg, frozen_provider)
        store = Store(out)
        try:
            store.init_exam(
                cfg,
                exams,
                golds,
                git_state(root),
                current_code(),
                getattr(adapter, "version", "unknown"),
                stop.max_consecutive_errors,
            )
            if frozen_provider is not None:
                store.set_meta("frozen_exam_binding", frozen_provider.install(out))
        finally:
            store.close()
        from .export import export_all

        export_all(out)  # exam.jsonl/gold.jsonl 을 재개 전 변조 탐지 기준으로 먼저 고정
    except BaseException:
        lock.release()
        shutil.rmtree(
            out, ignore_errors=True
        )  # 우리가 방금 원자적으로 만든 빈/미완성 디렉터리만 정리
        raise
    try:
        return _execute(out, cfg, stop.stop_after, stop.max_consecutive_errors, 0, adapter, emit)
    finally:
        lock.release()


def resume_run(
    run_id: str,
    stop: StopConditions | None = None,
    adapter: Adapter | None = None,
    emit: Callable[[str], None] = print,
    repo_root: Path | None = None,
    base_dir: str | Path | None = None,
    approve_error_resume: str | None = None,
    allow_code_change: str | None = None,
    policy_reason: str | None = None,
) -> RunResult:
    root = repo_root or find_repo_root()
    stop = stop or StopConditions()
    stop.validate()
    try:
        out = run_dir_for(root, base_dir, run_id)
    except PathError as e:
        raise ConfigError(str(e)) from e
    if not (out / "state.sqlite").exists():
        raise ConfigError(f"run 을 찾을 수 없음: {run_id}")
    if is_legacy_run(out):  # 잠금 파일을 만들기 전에 차단: legacy 디렉터리에 아무것도 쓰지 않는다
        raise LegacyRunError("legacy_schema")
    with RunLock(out / "run.lock"):  # 검증과 실행을 하나의 잠금으로(두 단계 사이 경합 제거)
        store = Store(out)
        try:
            cfg = LabConfig.from_json(store.get_meta("config"))
            verify_integrity(store, cfg)
            if store.get_meta("frozen_exam_binding"):
                from .frozen_provider import verify_run_binding

                try:
                    verify_run_binding(store, cfg, out)
                except (ValueError, KeyError, OSError) as exc:
                    raise IntegrityError("frozen_exam_integrity") from exc
                if adapter is not None and not getattr(adapter, "is_mock", False):
                    raise IntegrityError("frozen_fixture_requires_mock")
            cur = current_code()
            hist = store.get_meta("code_history") or []
            if hist and cur["fingerprint"] != hist[-1]["fingerprint"]:
                if not (isinstance(allow_code_change, str) and allow_code_change.strip()):
                    raise CodeChangeError(
                        f"Lab 코드 fingerprint 가 run 시작 시점과 다름({hist[-1]['fingerprint'][:12]}…→"
                        f"{cur['fingerprint'][:12]}…): 서로 다른 코드 결과를 섞지 않도록 재개를 차단함. "
                        "의도한 변경이면 사유와 함께 명시적으로 허용해야 함"
                    )
                hist.append(
                    {
                        "fingerprint": cur["fingerprint"],
                        "from_completed": len(store.done_keys()),
                        "reason": allow_code_change.strip(),
                    }
                )
                store.set_meta("code_history", hist)
                store.set_meta("code", cur)
                store.set_meta("mixed_code_versions", True)
                store.event("code_change_allowed", json.dumps(hist[-1], ensure_ascii=False))
            if store.get_meta("status") == "completed":
                emit(f"[run {run_id}] 이미 완료된 실행입니다. 추가 처리 없음.")
                return RunResult(run_id, out, "completed", None, 0)
            msg = reconcile_checkpoint(store)
            if msg:
                emit(f"[run {run_id}] {msg}")
            stop_f = out / STOP_FILE
            if stop_f.exists():
                stop_f.unlink()
                store.event("stop_file_cleared", "resume")
            prev_status, prev_reason = store.get_meta("status"), store.get_meta("stop_reason")
            counter = store.trailing_failures()
            if prev_status == "stopped_errors":
                if not (isinstance(approve_error_resume, str) and approve_error_resume.strip()):
                    raise ResumePolicyError(
                        f"반복 오류({prev_reason})로 자동 중단된 run 입니다. 원인을 확인한 뒤 "
                        "사유와 함께 명시적으로 재개를 승인해야 합니다(--approve-error-resume)"
                    )
                store.event(
                    "resume_after_error_stop_approved",
                    json.dumps(
                        {
                            "previous_status": prev_status,
                            "previous_reason": prev_reason,
                            "reason": approve_error_resume.strip(),
                            "error_counter_reset_from": counter,
                        },
                        ensure_ascii=False,
                    ),
                )
                counter = 0
            policy = store.get_meta("stop_policy") or {"max_consecutive_errors": None}
            max_err = policy.get("max_consecutive_errors")
            if stop.max_consecutive_errors is not None and stop.max_consecutive_errors != max_err:
                if not (isinstance(policy_reason, str) and policy_reason.strip()):
                    raise ResumePolicyError(
                        "중단 정책(max_consecutive_errors)을 바꾸려면 사유가 필요합니다(--policy-reason)"
                    )
                store.event(
                    "stop_policy_changed",
                    json.dumps(
                        {
                            "before": max_err,
                            "after": stop.max_consecutive_errors,
                            "reason": policy_reason.strip(),
                        },
                        ensure_ascii=False,
                    ),
                )
                max_err = stop.max_consecutive_errors
                store.set_meta("stop_policy", {"max_consecutive_errors": max_err})
            store.set_meta("resume_count", store.get_meta("resume_count", 0) + 1)
            store.event("resume", f"completed={len(store.done_keys())}")
        finally:
            store.close()
        return _execute(out, cfg, stop.stop_after, max_err, counter, adapter, emit)


def _execute(
    out: Path,
    cfg: LabConfig,
    stop_after: int | None,
    max_err: int | None,
    counter: int,
    adapter: Adapter | None,
    emit: Callable[[str], None],
) -> RunResult:
    """호출자가 run 잠금을 보유한 상태에서 실행한다."""
    adapter = adapter or make_adapter(cfg)
    prog = Progress(emit)
    interrupted = {"flag": False}

    def _sig(_s, _f):
        interrupted["flag"] = True

    try:
        old = signal.signal(signal.SIGINT, _sig)
    except ValueError:  # 메인 스레드가 아니면 설치 불가
        old = None
    status, reason, processed, kbd = "completed", None, 0, False
    store = Store(out)
    try:
        try:
            exams, golds = store.load_exam()
            gold_by = {(r, g.qid): g for r, gs in golds.items() for g in gs}
            done = store.done_keys()
            store.set_meta("status", "running")
            store.set_meta("stop_reason", None)
            store.set_meta("started_at", store.get_meta("started_at") or _now())
            write_checkpoint(store, "running")
            prog.header(cfg.run_id, store.total_planned(), len(done))
            t0 = time.monotonic()
            consecutive = counter
            for r in sorted(exams):
                for it in exams[r]:
                    key = (r, it.qid)
                    if key in done:
                        continue
                    if interrupted["flag"] or (out / STOP_FILE).exists():
                        status, reason = "interrupted", "사용자 요청 중단"
                        break
                    if stop_after is not None and processed >= stop_after:
                        status, reason = "stopped_early", f"stop_after={stop_after}"
                        break
                    q = PublicQuestion(
                        it.qid, it.question, r
                    )  # category·difficulty·Gold 는 전달하지 않는다
                    resp, attempts, kind, note = _call(adapter, q, cfg)
                    gold = gold_by[key]
                    if resp is None:
                        grade = grade_failure(r, it.qid, gold, kind == "timeout", note)
                    else:
                        try:
                            grade = grade_response(r, it.qid, gold, resp)
                        except Exception:  # noqa: BLE001 - 채점 예외도 문항 오류로 기록
                            attempts.append(
                                {
                                    "attempt": attempts[-1]["attempt"] + 1,
                                    "status": "grading_error",
                                    "error": "grading_failed",
                                }
                            )
                            resp = None
                            grade = grade_failure(r, it.qid, gold, False, "grading_failed")
                    store.record_item(r, it.qid, attempts, resp, grade)
                    write_checkpoint(store, "running")
                    processed += 1
                    done.add(key)
                    prog.item(store, key, grade, t0)
                    consecutive = (
                        consecutive + 1 if grade.outcome in (Outcome.ERROR, Outcome.TIMEOUT) else 0
                    )
                    if max_err is not None and consecutive >= max_err:
                        status, reason = "stopped_errors", f"연속 오류 {consecutive}회"
                        break
                if status != "completed":
                    break
            if status == "completed" and len(store.done_keys()) < store.total_planned():
                status = "interrupted"
        except KeyboardInterrupt:
            status, reason, kbd = "interrupted", "KeyboardInterrupt", True
        except (sqlite3.Error, OSError) as e:
            _abort_system(store, e)
            raise SystemRunError(
                f"시스템 오류로 실행을 중단했습니다({type(e).__name__}). 재개 전 무결성 검증이 필요합니다"
            ) from e
        try:
            store.set_meta("status", status)
            store.set_meta("stop_reason", reason)
            store.set_meta("ended_at", _now())
            store.event("end", f"{status}: {reason}")
            write_checkpoint(store, status)
        except (sqlite3.Error, OSError) as e:
            raise SystemRunError(f"종료 기록 실패({type(e).__name__})") from e
    finally:
        store.close()
        if old is not None:
            signal.signal(signal.SIGINT, old)
    from .export import export_all

    export_all(out)
    if kbd:
        raise KeyboardInterrupt
    return RunResult(cfg.run_id, out, status, reason, processed)


def _abort_system(store: Store, e: Exception) -> None:
    """시스템 오류 시 가능한 범위에서만 상태를 남긴다(실패해도 원래 오류를 가리지 않는다)."""
    try:
        store.set_meta("status", "aborted_system_error")
        store.set_meta("stop_reason", type(e).__name__)
        store.event("system_error", type(e).__name__)
    except Exception:  # noqa: BLE001
        pass


def _now() -> str:
    from .storage import now

    return now()


__all__ = [
    "CodeChangeError",
    "IntegrityError",
    "LegacyRunError",
    "LockedError",
    "ResumePolicyError",
    "RunResult",
    "SystemRunError",
    "make_adapter",
    "resume_run",
    "run_active",
    "start_run",
]
