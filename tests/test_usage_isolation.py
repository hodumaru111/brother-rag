# ruff: noqa: F811  (env 는 test_harness_resume_wire 에서 가져온 fixture)
"""타임아웃 이후 문항별 사용량 격리·원장 대조·비용 가드 핵심 반례. Mock/합성 fixture 만 — API 호출 0.

1) 재현: 예전 방식(공용 임베딩 원장 + answer_with_timeout)에서는 시간 초과한 문항의 늦은 호출이 **다음 문항 기록에 섞인다**.
2) 수정: scope 별 원장·run_scoped·drain·원장 대조가 그것을 막고, 타임아웃 이전에 일어난 실제 호출·비용을 보존한다.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from brag.generate.llm import LLMClient
from brag.pipeline import answer_with_timeout
from brag.runtime import Deadline
from brag.schemas import LLMCall, PipelineResult, Status
from exp_day5 import experiment_plan as ep
from exp_day5.budget_guard import Budget, BudgetAbort, install_backend_budget
from exp_day5.run_resume import read_rows
from exp_day5.scope_ctx import current_scope, scope_context
from exp_day5.usage_scope import (
    ScopedLedger,
    drain,
    read_ledger,
    reconcile_usage,
    run_scoped,
    usage_for_record,
)
from tests.test_experiment_harness import (  # noqa: F401
    FakeBackend,
    FakePipe,
    LLMPipe,
    approval_for,
    base_argv,
    dry_plan,
    env,
    invoke,
)


def emb(tokens=5):
    return LLMCall(model="text-embedding-3-small", purpose="other", input_tokens=tokens)


class P:
    """question → 동작 사전을 가진 가짜 파이프라인(answer(question, deadline))."""

    def __init__(self, behaviors):
        self.behaviors = behaviors

    def answer(self, question, deadline, trace=None):
        return self.behaviors[question]()


# ═════════════ 1) 재현: 예전 방식은 다음 문항에 섞인다 ═════════════
def test_reproduction_shared_list_ledger_leaks_late_call_into_next_question():
    shared: list[LLMCall] = []  # 예전 하네스: 문항 사이에 clear() 하는 공용 원장

    def slow_q1():
        shared.append(emb(11))  # 시간 초과 이전 호출
        time.sleep(0.15)
        shared.append(emb(99))  # 취소되지 않은 작업 스레드의 늦은 호출
        return PipelineResult(status=Status.ANSWERED, answer="q1")

    def q2():
        time.sleep(0.3)  # q2 가 실행되는 동안 q1 의 늦은 호출이 도착한다
        shared.append(emb(22))
        return PipelineResult(status=Status.ANSWERED, answer="q2")

    pipe = P({"q1": slow_q1, "q2": q2})
    shared.clear()
    r1, _ = answer_with_timeout(pipe, "q1", 0.03)
    assert r1.status == Status.TIMEOUT and r1.llm_calls == []  # 호출 기록 유실(문제 1)
    shared.clear()  # 예전 하네스의 문항 간 초기화
    r2, _ = answer_with_timeout(pipe, "q2", 5)
    r2.llm_calls += list(shared)
    tokens = sorted(c.input_tokens for c in r2.llm_calls)
    assert tokens == [22, 99]  # q2 기록에 q1 의 늦은 호출(99)이 섞였다 — 재현(문제 2)


def test_scoped_ledger_keeps_late_call_out_of_the_next_question_and_preserves_it():
    ledger = ScopedLedger()

    def slow_q1():
        ledger.append(emb(11))
        time.sleep(0.15)
        ledger.append(emb(99))
        return PipelineResult(status=Status.ANSWERED, answer="q1")

    def q2():
        time.sleep(0.3)
        ledger.append(emb(22))
        return PipelineResult(status=Status.ANSWERED, answer="q2")

    pipe = P({"q1": slow_q1, "q2": q2})
    r1, _, f1 = run_scoped(pipe, "q1", 0.03, None, "s/q1")
    assert r1.status == Status.TIMEOUT
    calls1 = ledger.close("s/q1")  # q1 기록을 쓰는 시점: 그때까지의 호출만 q1 기록에
    assert [c.input_tokens for c in calls1] == [11]  # 타임아웃 이전 실제 호출 보존
    r2, _, _ = run_scoped(pipe, "q2", 5, None, "s/q2")  # drain 없이 곧바로 다음 문항(최악의 경우)
    calls2 = ledger.close("s/q2")
    assert [c.input_tokens for c in calls2] == [22]  # q2 기록은 자기 호출뿐 — 섞이지 않는다
    assert drain(f1, 2.0)
    assert [c.input_tokens for c in ledger.late_calls("s/q1")] == [
        99
    ]  # 늦은 호출은 q1 의 late 로 보존
    assert r2.status == Status.ANSWERED


def test_scope_is_thread_local_and_restored():
    assert current_scope() == "unscoped"
    seen = {}

    def other():
        seen["scope"] = current_scope()

    with scope_context("a/q"):
        assert current_scope() == "a/q"
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert (
        seen["scope"] == "unscoped" and current_scope() == "unscoped"
    )  # 다른 스레드는 scope 를 상속하지 않는다


def test_pipeline_runs_in_one_worker_thread_without_spawning_more():
    """scope 가 thread-local 이라는 가정의 근거: 파이프라인 안에서 스레드를 더 만들지 않는다(만들면 이 시험이 알려 준다)."""
    root = Path(__file__).resolve().parents[1] / "src" / "brag"
    hits = []
    for f in root.rglob("*.py"):
        if "app" in f.parts:  # 서버·UI 는 파이프라인 밖
            continue
        t = f.read_text(encoding="utf-8")
        if "threading.Thread" in t or "ThreadPoolExecutor(" in t or "asyncio" in t:
            hits.append(f.name)
    assert hits == ["pipeline.py"]  # answer_with_timeout 의 단일 작업 스레드 하나뿐


# ═════════════ run_scoped 는 answer_with_timeout 과 같은 규칙 ═════════════
@pytest.mark.parametrize("kind", ["ok", "error", "notimpl", "slow"])
def test_run_scoped_parity_with_answer_with_timeout(kind):
    def make():
        if kind == "ok":
            return PipelineResult(status=Status.ANSWERED, answer="a")
        if kind == "error":
            raise ValueError("boom")
        if kind == "notimpl":
            raise NotImplementedError("x")
        time.sleep(0.2)
        return PipelineResult(status=Status.ANSWERED, answer="late")

    pipe = P({"q": make})
    a, _ = answer_with_timeout(pipe, "q", 0.05)
    b, _, fut = run_scoped(pipe, "q", 0.05, None, "s")
    drain(fut, 2.0)
    assert (a.status, a.error_stage, a.error_message) == (b.status, b.error_stage, b.error_message)


# ═════════════ 비용 원장: 타임아웃 이전·이후 호출 모두 해당 문항에 귀속 ═════════════
def make_budget(tmp_path, **kw):
    base = {
        "max_chat_calls": 50,
        "max_judge_calls": 50,
        "max_embedding_calls": 50,
        "max_cost": 1.0,
        "in_price": 0.1,
        "out_price": 0.5,
        "emb_price": 0.02,
        "state_path": tmp_path / "state.json",
        "ledger_path": tmp_path / "ledger.jsonl",
    }
    base.update(kw)
    return Budget(**base)


class TwoCallPipe:
    """q1: 타임아웃 이전에 1회, 이후(늦게)에 1회 호출. 그 밖의 문항: 1회."""

    def __init__(self, client):
        self.client = client

    def call(self):
        self.client.backend.complete(user="x" * 20, system=None, max_tokens=20)

    def answer(self, question, deadline, trace=None):
        self.call()
        if question == "q1":
            time.sleep(0.15)
            self.call()  # 시간 초과 뒤 늦게 도착하는 호출
        return PipelineResult(status=Status.ANSWERED, answer=question)


def test_late_call_after_timeout_is_attributed_to_the_timed_out_question_with_its_cost(tmp_path):
    b = make_budget(tmp_path)
    client = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(client, b, kind="chat")
    pipe = TwoCallPipe(client)
    r1, _, f1 = run_scoped(pipe, "q1", 0.03, None, "s/q1")
    assert r1.status == Status.TIMEOUT
    assert drain(f1, 2.0)  # 취소 불가 → 끝나기를 기다려 늦은 호출까지 확정
    r2, _, f2 = run_scoped(pipe, "q2", 2.0, None, "s/q2")
    assert r2.status == Status.ANSWERED and drain(f2, 1.0)
    rows = read_ledger(b.ledger_path)
    u1, u2 = usage_for_record(rows, "s/q1"), usage_for_record(rows, "s/q2")
    assert (
        u1["calls"]["chat"] == 2 and u1["complete"] and u1["cost_usd"] == pytest.approx(2 * 1.5e-5)
    )  # 이전+이후 호출·비용 모두 q1 에
    assert u2["calls"]["chat"] == 1 and u2["cost_usd"] == pytest.approx(1.5e-5)  # q2 는 자기 호출만
    rec = reconcile_usage(rows, b.snapshot())
    assert rec["consistent"] and rec["calls"]["chat"] == 3 and rec["unknown_usage_calls"] == 0
    assert rec["cost_usd"] == pytest.approx(b.cost)  # 문항별 합 == 전체 비용 원장


def test_unsettled_worker_is_detected_and_its_late_cost_still_lands_in_the_ledger(tmp_path):
    b = make_budget(tmp_path)
    client = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(client, b, kind="chat")
    r1, _, f1 = run_scoped(TwoCallPipe(client), "q1", 0.03, None, "s/q1")
    assert r1.status == Status.TIMEOUT
    assert (
        drain(f1, 0.01) is False
    )  # 아직 실행 중 — 취소할 수 없으므로 하네스는 여기서 실행을 중단한다
    mid = usage_for_record(read_ledger(b.ledger_path), "s/q1")
    assert mid["calls"]["chat"] == 1  # 그 시점 관측치는 하한
    assert drain(f1, 2.0)
    assert (
        usage_for_record(read_ledger(b.ledger_path), "s/q1")["calls"]["chat"] == 2
    )  # 끝난 뒤 늦은 비용도 q1 로 보존


# ═════════════ 재개: 원장이 정본, 응답 못 받은 호출은 UNKNOWN ═════════════
def write_events(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def test_resume_rebuilds_usage_from_ledger_and_never_double_counts(tmp_path):
    b1 = make_budget(tmp_path)
    c = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(c, b1, kind="chat")
    for _ in range(3):
        c.backend.complete(user="x", system=None, max_tokens=10)
    st_before = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    b2 = make_budget(tmp_path)  # 재개
    assert (
        b2.calls == b1.calls and b2.cost == pytest.approx(b1.cost) and not b2.reconciled_from_ledger
    )
    assert b2.snapshot()["calls"] == st_before["calls"]  # 같은 원장을 두 번 읽어도 늘지 않는다
    assert make_budget(tmp_path).calls == b1.calls


def test_state_file_older_than_ledger_is_reconciled_to_the_ledger(tmp_path):
    b1 = make_budget(tmp_path)
    c = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(c, b1, kind="chat")
    c.backend.complete(user="x", system=None, max_tokens=10)
    stale = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    c.backend.complete(
        user="x", system=None, max_tokens=10
    )  # 원장은 2건, 상태 파일은 (중단 때문에) 1건에 머문 상황을 만든다
    (tmp_path / "state.json").write_text(json.dumps(stale), encoding="utf-8")
    b2 = make_budget(tmp_path)
    assert b2.calls["chat"] == 2 and b2.reconciled_from_ledger is True  # 원장 기준으로 복원


def test_call_without_end_event_is_unknown_usage_not_estimated_and_reserved_for_cost_cap(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    write_events(
        ledger,
        [
            {
                "event": "start",
                "id": "c-0",
                "kind": "chat",
                "scope": "s/q1",
                "worst_usd": 0.4,
            },  # 응답 전에 끊긴 호출
            {"event": "start", "id": "c-1", "kind": "chat", "scope": "s/q2", "worst_usd": 0.1},
            {"event": "end", "id": "c-1", "in": 100, "out": 10, "tokens": 0, "cost_usd": 0.0001},
        ],
    )
    b = make_budget(tmp_path, max_cost=0.5)
    snap = b.snapshot()
    assert snap["unknown_usage_calls"] == 1 and snap["calls"]["chat"] == 2
    assert snap["cost_usd"] == pytest.approx(0.0001)  # 측정값에 UNKNOWN 호출 비용을 더하지 않는다
    assert snap["reserved_unknown_usd"] == pytest.approx(0.4)  # 호출 직전 최악 상한만 따로 예약
    c = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(
        BudgetAbort, match="UNKNOWN 예약"
    ):  # 0.0001 + 0.4 + 다음 호출 최악이 한도 0.5 를 넘기기 전에 막힌다
        for _ in range(8):
            c.backend.complete(user="x" * 3_000_000, system=None, max_tokens=20)
    u = usage_for_record(read_ledger(ledger), "s/q1")
    assert u["unknown_calls"] == 1 and u["complete"] is False  # 문항 사용량은 하한(UNKNOWN)


def test_failed_calls_are_counted_as_calls_with_unknown_usage(tmp_path):
    class Boom(Exception):
        pass

    class Failing:
        def complete(self, **kw):
            raise Boom("5xx")

    b = make_budget(tmp_path)
    c = SimpleNamespace(backend=Failing())
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(Boom):
        c.backend.complete(user="x", system=None, max_tokens=10)
    assert b.calls["chat"] == 1 and b.failed_calls == 1 and b.cost == 0.0
    assert make_budget(tmp_path).failed_calls == 1  # 재개 후에도 유지
    with scope_context("s/q"):
        assert usage_for_record(read_ledger(b.ledger_path), "unscoped")["failed_calls"] == 1


def test_reconcile_usage_detects_a_state_that_disagrees_with_the_ledger(tmp_path):
    b = make_budget(tmp_path)
    c = SimpleNamespace(backend=FakeBackend())
    install_backend_budget(c, b, kind="chat")
    with scope_context("s/q1"):
        c.backend.complete(user="x", system=None, max_tokens=10)
    rows = read_ledger(b.ledger_path)
    assert reconcile_usage(rows, b.snapshot())["consistent"]
    bad = b.snapshot() | {"calls": {"chat": 9, "judge": 0, "embedding": 0}}
    out = reconcile_usage(rows, bad)
    assert not out["consistent"] and "state.calls" in out["problems"][0]


# ═════════════ 비용 안전장치 핵심 반례 ═════════════
def real_client(backend, retries=1):
    cfg = {
        "generation": {"model": "m", "max_output_tokens": 20},
        "max_retries": retries,
        "pricing": {},
    }
    return LLMClient(cfg, backend=backend)


class FlakyOnce:
    def __init__(self):
        self.n = 0

    def complete(self, **kw):
        self.n += 1
        if self.n == 1:
            raise ConnectionError("transient")
        return SimpleNamespace(text="ok", input_tokens=10, output_tokens=2, model="m")


def test_generation_retries_count_against_the_call_limit(tmp_path):
    b = make_budget(tmp_path, max_chat_calls=1)
    be = FlakyOnce()
    client = real_client(be)
    install_backend_budget(client, b, kind="chat")
    with pytest.raises(
        BudgetAbort, match="chat 호출 예산 1 소진"
    ):  # 재시도(=새 백엔드 호출)가 상한 안에서 막힌다
        client.complete("hello", Deadline(30), purpose="generate")
    assert be.n == 1  # 두 번째 시도는 백엔드에 닿지 않았다
    b2 = make_budget(tmp_path / "x", max_chat_calls=2)
    be2 = FlakyOnce()
    c2 = real_client(be2)
    install_backend_budget(c2, b2, kind="chat")
    text, calls = c2.complete("hello", Deadline(30), purpose="generate")
    assert text == "ok" and b2.calls["chat"] == 2 and b2.failed_calls == 1  # 재시도까지 2회로 센다


def test_judge_retries_and_zero_judge_cap_are_enforced(tmp_path):
    from unittest.mock import patch

    from exp_day5 import llm_grade

    class Bad:
        n = 0

        def complete(self, **kw):
            Bad.n += 1
            return SimpleNamespace(text="not-json", input_tokens=10, output_tokens=2, model="m")

    def grader(budget_kw, cache):
        b = make_budget(tmp_path / cache, **budget_kw)
        client = real_client(Bad(), retries=0)
        install_backend_budget(client, b, kind="judge")
        with (
            patch("brag.generate.llm.LLMClient", return_value=client),
            patch("brag.config.load_config", return_value={"generation": {"model": "m"}}),
        ):
            return llm_grade.Grader("x", tmp_path / cache / "c.jsonl", workers=1), b

    it = {"qid": "q", "question": "Q", "answerable": True, "gold_answer": "a", "key_facts": ["a"]}
    g, b = grader({"max_judge_calls": 4}, "a")
    assert g._grade_one(it, "ans")["answer_score"] is None  # 파싱 실패 → 재시도 1회 → 미채점
    assert b.calls["judge"] == 2  # 채점 재시도도 judge 호출 수에 들어간다
    g0, b0 = grader({"max_judge_calls": 0}, "b")
    with pytest.raises(
        BudgetAbort, match="judge 호출 예산 0"
    ):  # 승인 범위(0) 밖의 채점은 요청 전에 차단
        g0._grade_one(it, "ans")
    assert Bad.n == 2  # 두 번째 grader 는 백엔드에 한 번도 닿지 않았다


def test_embedding_calls_beyond_the_approved_cap_are_blocked_before_the_request(tmp_path):
    from exp_day5.budget_guard import install_embedding_guard

    class Emb:
        n = 0

        def create(self, *a, **kw):
            Emb.n += 1
            return SimpleNamespace(usage=SimpleNamespace(total_tokens=10))

    b = make_budget(tmp_path, max_embedding_calls=1)
    restore = install_embedding_guard(b, Emb)
    Emb().create(input="a")
    with pytest.raises(BudgetAbort, match="embedding 호출 예산 1 소진"):
        Emb().create(input="b")
    restore()
    assert Emb.n == 1


def test_cache_contract_change_adds_judge_calls_to_the_precomputed_estimate(tmp_path):
    from unittest.mock import patch

    from exp_day5 import llm_grade

    it = {"qid": "q1", "question": "Q", "answerable": True, "gold_answer": "a", "key_facts": ["a"]}
    recs = {"q1": {"status": "answered", "answer": "alpha"}}
    with patch("brag.config.load_config", return_value={"generation": {"model": "m"}}):
        g = llm_grade.Grader("x", tmp_path / "c.jsonl", offline=True)
    g.cache[g.identity(it, "alpha")] = {"answer_score": 1.0}
    assert ep.judge_cache_misses({"q1": it}, recs, g) == (1, 0)  # 같은 채점 계약: 호출 0
    with patch.object(llm_grade, "PROMPT", llm_grade.PROMPT + "\n추가 규칙"):
        assert ep.judge_cache_misses({"q1": it}, recs, g) == (
            1,
            1,
        )  # 프롬프트가 바뀌면 사전 계산에 호출 1건이 추가된다
    with patch.object(llm_grade, "GRADING_POLICY", "fact-mean-v2"):
        assert ep.judge_cache_misses({"q1": it}, recs, g) == (1, 1)


# ═════════════ 하네스 통합 ═════════════
class LateLedgerPipe(FakePipe):
    """q1: 타임아웃 이전에 임베딩 기록 1건, 이후 늦게 1건. 그 밖: 1건. chat 호출도 1회(가드가 센다)."""

    def __init__(self, cfg, ledger_box):
        super().__init__(cfg)
        self.box = ledger_box
        self.llm = SimpleNamespace(backend=FakeBackend())

    def _chat(self):
        self.llm.backend.complete(model="m", system=None, user="x" * 20, max_tokens=20)

    def answer(self, question, deadline, trace=None):
        self._chat()
        self.box["ledger"].append(emb(7))
        if "q1" in question:
            time.sleep(0.2)
            self._chat()
            self.box["ledger"].append(emb(77))  # 시간 초과 뒤 늦은 임베딩 기록
        return super().answer(question, deadline, trace)


def run_late(env, *extra, drain_s=None):
    env.cfg["api"] = {**env.cfg["api"], "server_timeout_s": 0.05}
    box = {}

    def meter(cfg, ledger):
        box["ledger"] = ledger
        return nullcontext()

    pipe = LateLedgerPipe(env.cfg, box)
    argv = base_argv(env, "--timeout-mode", "server", *extra)
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "ap.json", scale=20)
    tail = ["--drain-s", str(drain_s)] if drain_s is not None else []
    invoke(env, argv + tail + ["--execute", "--approval", str(ap)], pipe, meter=meter)
    return box


def test_harness_isolates_timeout_records_and_preserves_late_usage(env):
    box = run_late(env)
    d = env.out / "v16" / "max30" / "r1"
    recs = {r["qid"]: r for r in read_rows(d / "records.jsonl")}
    tr = {t["qid"]: t for t in read_rows(d / "trace.jsonl")}
    assert (
        recs["q1"]["status"] == "timeout" and recs["q2"]["status"] == "answered"
    )  # 다음 문항 정상 처리
    assert [c["input_tokens"] for c in recs["q1"]["llm_calls"]] == [7]  # 타임아웃 이전 호출 보존
    assert [c["input_tokens"] for c in recs["q2"]["llm_calls"]] == [
        7
    ]  # q2 기록에 q1 의 늦은 기록(77)이 섞이지 않았다
    assert [c.input_tokens for c in box["ledger"].late_calls("v16/max30/r1/q1")] == [
        77
    ]  # 늦은 기록은 q1 의 late 로 보존
    h1, h2 = tr["q1"]["harness"], tr["q2"]["harness"]
    assert (
        h1["settled"] is True and h1["usage_observed"]["calls"]["chat"] == 2
    )  # 타임아웃 뒤 늦은 chat 호출도 q1 사용량
    assert h2["usage_observed"]["calls"]["chat"] == 1 and h2["usage_status"] == "KNOWN_FROM_LEDGER"
    rec = json.loads((env.out / "usage_reconciliation.json").read_text(encoding="utf-8"))
    assert rec["consistent"] and rec["calls"]["chat"] == 3 and rec["unknown_usage_calls"] == 0
    assert rec["by_scope"]["v16/max30/r1/q1"]["calls"]["chat"] == 2
    st = json.loads((env.out / "budget_state.json").read_text(encoding="utf-8"))
    assert st["calls"]["chat"] == rec["calls"]["chat"] and st["cost_usd"] == pytest.approx(
        rec["cost_usd"]
    )


def test_harness_stops_safely_when_the_timed_out_worker_cannot_be_settled_and_resumes_without_duplicates(
    env, capsys
):
    env.cfg["api"] = {**env.cfg["api"], "server_timeout_s": 0.05}
    box = {}
    pipe = LateLedgerPipe(env.cfg, box)

    def meter(cfg, ledger):
        box["ledger"] = ledger
        return nullcontext()

    argv = base_argv(env, "--timeout-mode", "server")
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "ap.json", scale=20)
    with pytest.raises(SystemExit) as ei:
        invoke(
            env, argv + ["--drain-s", "0.01", "--execute", "--approval", str(ap)], pipe, meter=meter
        )
    assert ei.value.code == 4 and "UNSETTLED-TIMEOUT" in capsys.readouterr().out
    d = env.out / "v16" / "max30" / "r1"
    recs = read_rows(d / "records.jsonl")
    assert [r["qid"] for r in recs] == ["q1"] and recs[0][
        "status"
    ] == "timeout"  # 시간 초과 문항은 기록되고 q2 는 시작하지 않았다
    h = read_rows(d / "trace.jsonl")[0]["harness"]
    assert (
        h["settled"] is False and h["usage_status"] == "UNKNOWN_LOWER_BOUND"
    )  # 확정할 수 없으면 UNKNOWN(추정 안 함)
    assert len(read_rows(d / "api/records.jsonl")) == 1
    time.sleep(0.5)  # 버려진 스레드가 끝나며 늦은 호출이 원장에 도착한다
    # 재개: 같은 --out, 같은 계획 → q1 은 다시 하지 않고 q2 만, 사용량은 중복·초기화 없이 누적
    pipe2 = LateLedgerPipe(env.cfg, box)
    invoke(env, argv + ["--execute", "--approval", str(ap)], pipe2, meter=meter)
    assert len(pipe2.calls) == 1 and "q2" in pipe2.calls[0]
    assert [r["qid"] for r in read_rows(d / "records.jsonl")] == ["q1", "q2"]
    rec = json.loads((env.out / "usage_reconciliation.json").read_text(encoding="utf-8"))
    st = json.loads((env.out / "budget_state.json").read_text(encoding="utf-8"))
    assert (
        rec["consistent"] and rec["calls"]["chat"] == 3
    )  # q1(이전+늦은) 2 + q2 1 — 중복도 누락도 없다
    assert st["calls"]["chat"] == 3 and rec["by_scope"]["v16/max30/r1/q1"]["calls"]["chat"] == 2


def test_cost_warning_when_actual_spend_exceeds_the_pre_estimate(env, capsys):
    argv = base_argv(env)
    plan = dry_plan(env, argv)
    ap = approval_for(
        plan, env.tmp / "ap.json", scale=1000
    )  # 상한을 넉넉히 → 중단 없이 경고만 확인
    pipe = LLMPipe(env.cfg, n_calls=400)  # 사전 추정(문항당 chat 1~2회)을 크게 넘는 실제 사용
    invoke(env, argv + ["--execute", "--approval", str(ap)], pipe)
    out = capsys.readouterr().out
    assert "COST-WARN" in out and "승인 상한" in out  # 알리기만 한다 — 중단은 승인 상한이 한다
    assert json.loads((env.out / "usage_reconciliation.json").read_text(encoding="utf-8"))[
        "consistent"
    ]


def test_guard_is_described_as_local_guard_not_provider_limit(tmp_path):
    b = make_budget(tmp_path)
    assert "공급자가 강제하는 지출 한도가 아님" in b.snapshot()["note"]
    import exp_day5.budget_guard as bg

    assert "공급자가 강제하는 지출 한도가 아니다" in (bg.__doc__ or "")
