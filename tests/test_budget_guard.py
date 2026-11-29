"""유료 호출 예산 가드·승인 기록 검증(exp_day5.budget_guard) — 가짜 백엔드만, API 호출 0.

원본(V7 회귀 도구의 Budget·승인 스키마 v2)에서 이식한 규칙이 새 위치에서도 지켜지는지 + 이번에 일반화한 부분(judge 구분, 계획 해시 묶음,
누적 상태 보존)을 시험한다.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from exp_day5.budget_guard import (
    Budget,
    BudgetAbort,
    install_backend_budget,
    install_embedding_guard,
    load_approval,
    validate_approval,
)


def budget(tmp_path=None, **kw):
    base = {
        "max_chat_calls": 3,
        "max_judge_calls": 2,
        "max_embedding_calls": 2,
        "max_cost": 1.0,
        "in_price": 0.1,
        "out_price": 0.5,
        "emb_price": 0.02,
    }
    base.update(kw)
    if tmp_path is not None:
        base.setdefault("state_path", tmp_path / "state.json")
        base.setdefault("ledger_path", tmp_path / "ledger.jsonl")
    return Budget(**base)


def comp(i=100, o=10):
    return SimpleNamespace(input_tokens=i, output_tokens=o, text="ok", model="m")


class Backend:
    def __init__(self, fail=None, usage=(100, 10)):
        self.calls, self.fail, self.usage = 0, fail, usage

    def complete(self, **kw):
        self.calls += 1
        if self.fail:
            raise self.fail
        return comp(*self.usage)


def client(backend):
    return SimpleNamespace(backend=backend)


def call(c, n=1, **kw):
    for _ in range(n):
        c.backend.complete(user="x" * 10, system=None, max_tokens=20, **kw)


# ───────────── 호출 수·종류·비용 상한 ─────────────
def test_chat_cap_aborts_before_the_call_and_is_not_swallowed_by_except_exception():
    b, be = budget(), Backend()
    c = client(be)
    install_backend_budget(c, b, kind="chat")
    call(c, 3)
    with pytest.raises(BudgetAbort, match="chat 호출 예산 3 소진"):
        call(c)
    assert be.calls == 3  # 네 번째는 백엔드에 닿지 않았다
    assert issubclass(BudgetAbort, BaseException) and not issubclass(BudgetAbort, Exception)
    try:
        try:
            call(c)
        except (
            Exception
        ):  # 파이프라인의 광범위한 예외 처리 — BudgetAbort 는 여기서 삼켜지면 안 된다
            pytest.fail("BudgetAbort 가 except Exception 에 잡혔다")
    except BudgetAbort:
        pass


def test_judge_and_chat_have_separate_caps_and_counts():
    b = budget()
    chat, judge = client(Backend()), client(Backend())
    install_backend_budget(chat, b, kind="chat")
    install_backend_budget(judge, b, kind="judge")
    call(judge, 2)  # judge 상한(2)은 chat 호출과 별개로 센다
    call(chat, 3)  # chat 상한(3)
    assert b.calls == {"chat": 3, "judge": 2, "embedding": 0}
    with pytest.raises(BudgetAbort, match="judge 호출 예산 2"):
        call(judge)
    with pytest.raises(BudgetAbort):  # 한 번 중단되면 이후 모든 호출이 막힌다
        call(chat)


def test_as_judge_context_counts_chat_backend_calls_as_judge():
    b = budget()
    c = client(Backend())
    install_backend_budget(c, b)  # kind 미지정 → 스레드의 as_judge 상태를 따른다
    with b.as_judge():
        call(c, 2)
    call(c, 1)
    assert b.calls["judge"] == 2 and b.calls["chat"] == 1


def test_cost_guard_uses_worst_case_before_the_call():
    b = budget(max_cost=0.000005)  # 입력 10자·출력 최대 20토큰의 최악 추정만으로도 초과
    c = client(Backend())
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(BudgetAbort, match="비용 보호"):
        call(c)
    assert c.backend.calls == 0


def test_missing_usage_blocks_following_calls():
    b = budget()
    c = client(Backend(usage=(0, 0)))
    install_backend_budget(c, b, kind="chat")
    call(c)  # 사용량 0 → 이후 차단
    with pytest.raises(BudgetAbort, match="사용량 확인 불가"):
        call(c)


def test_rate_limit_429_aborts_and_blocks_further_calls(tmp_path):
    class Rate(Exception):
        status_code = 429

    b = budget(tmp_path)
    c = client(Backend(fail=Rate()))
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(BudgetAbort, match="429"):
        call(c)
    assert (
        b.rate_limited
        and json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["rate_limited"]
    )
    c.backend.complete = lambda **k: comp()
    with pytest.raises(BudgetAbort):
        b.check_stop()


def test_stop_file_aborts_before_next_call(tmp_path):
    stop = tmp_path / "STOP.flag"
    b = budget(tmp_path, stop_file=stop)
    c = client(Backend())
    install_backend_budget(c, b, kind="chat")
    call(c)
    stop.write_text("x")
    with pytest.raises(BudgetAbort, match="정지 파일"):
        call(c)
    assert b.stopped_by_flag


def test_max_output_cap_rejects_oversized_requests():
    b = budget(max_output_cap=10)
    c = client(Backend())
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(BudgetAbort, match="출력 토큰 상한"):
        call(c)  # max_tokens=20 > 10


# ───────────── 상태 보존·누적 ─────────────
def test_usage_is_persisted_and_cumulative_across_restarts(tmp_path):
    b1 = budget(tmp_path)
    c1 = client(Backend())
    install_backend_budget(c1, b1, kind="chat")
    call(c1, 2)
    st = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert st["calls"]["chat"] == 2 and st["tokens"]["in"] == 200 and st["cost_usd"] > 0
    ev = [
        json.loads(x)["event"]
        for x in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert ev.count("start") == 2 and ev.count("end") == 2  # 호출마다 start→end 이벤트
    b2 = budget(tmp_path)  # 재개: 이전 사용량에서 이어서 센다(상한은 누적)
    assert b2.calls["chat"] == 2
    c2 = client(Backend())
    install_backend_budget(c2, b2, kind="chat")
    call(c2, 1)
    with pytest.raises(BudgetAbort):
        call(c2, 1)  # 누적 4번째
    assert c2.backend.calls == 1


def test_abort_persists_reason(tmp_path):
    b = budget(tmp_path, max_chat_calls=0)
    c = client(Backend())
    install_backend_budget(c, b, kind="chat")
    with pytest.raises(BudgetAbort):
        call(c)
    assert "소진" in json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["aborted"]


# ───────────── 임베딩 가드 ─────────────
def test_embedding_guard_counts_real_calls_and_restores():
    class Emb:
        def create(self, *a, **kw):
            return SimpleNamespace(usage=SimpleNamespace(total_tokens=20))

    b = budget()
    restore = install_embedding_guard(b, Emb)
    e = Emb()
    e.create(input=["abc"])
    e.create(input="x")
    assert b.calls["embedding"] == 2 and b.tokens["emb"] == 40
    with pytest.raises(BudgetAbort, match="embedding 호출 예산"):
        e.create(input="y")
    restore()
    assert e.create(input="z").usage.total_tokens == 20  # 원래 함수 복원


# ───────────── 승인 기록 검증 ─────────────
PLAN = {
    "plan_sha256": "p" * 64,
    "totals": {
        "chat_calls_max": 100,
        "judge_calls_max": 50,
        "embedding_calls_max": 200,
        "cost_usd_assumed_max": 0.5,
    },
}


def good():
    return {
        "approved_by": "a",
        "approved_at": "2026-11-29",
        "plan_sha256": "p" * 64,
        "max_chat_calls": 100,
        "max_judge_calls": 50,
        "max_embedding_calls": 200,
        "max_cost_usd": 0.5,
        "embedding_price_per_1m_usd": 0.02,
        "provider_limit_status": "enforced",
        "provider_hard_limit_usd": 5,
        "provider_hard_limit_confirmed_by": "b",
        "official_scoring_status": "closed",
    }


def test_valid_approval_passes():
    assert validate_approval(good(), PLAN) == []


def test_approval_is_bound_to_the_plan_hash():
    a = good() | {"plan_sha256": "q" * 64}
    assert any("plan_sha256" in p for p in validate_approval(a, PLAN))


@pytest.mark.parametrize("key", ["max_chat_calls", "max_judge_calls", "max_embedding_calls"])
def test_approval_caps_below_plan_max_are_blocked(key):
    probs = validate_approval(good() | {key: good()[key] - 1}, PLAN)
    assert any(key in p and "<" in p for p in probs)


def test_cost_cap_below_plan_assumed_max_is_blocked_and_missing_fields_reported():
    assert any("최대 비용" in p for p in validate_approval(good() | {"max_cost_usd": 0.1}, PLAN))
    a = good()
    del a["approved_by"], a["embedding_price_per_1m_usd"]
    probs = validate_approval(a, PLAN)
    assert any("approved_by" in p for p in probs) and any("임베딩 단가" in p for p in probs)


def test_provider_limit_status_rules_are_preserved():
    a = good() | {"provider_limit_status": "unknown"}
    assert any("확인되지 않음" in p for p in validate_approval(a, PLAN))
    a = good() | {"provider_limit_status": "not_enforced", "provider_hard_limit_usd": 0}
    probs = validate_approval(a, PLAN)
    assert len(probs) >= 3  # 확인자·근거, 위험 수용 2명, 키 소유자 동의
    ok = a | {
        "provider_limit_absence_confirmed_by": "x",
        "provider_limit_absence_evidence": "dashboard",
        "risk_acceptance_approved_by": ["a", "b"],
        "risk_acceptance_at": "t",
        "risk_acceptance_basis": "basis",
        "key_owner_consent": "owner",
    }
    assert validate_approval(ok, PLAN) == []


def test_official_scoring_protection_rules_are_preserved():
    assert any(
        "공식 채점 보호" in p
        for p in validate_approval(good() | {"official_scoring_status": None}, PLAN)
    )
    risk = good() | {
        "official_scoring_status": "risk_accepted_unconfirmed",
        "official_scoring_risk_accepted_by": "a",
        "official_scoring_risk_accepted_at": "t",
        "official_scoring_risk_basis": "b",
        "official_scoring_verified": False,
    }
    assert validate_approval(risk, PLAN) == []
    bad = risk | {"official_scoring_confirmed_by": "x"}  # 확인되지 않았다면서 확인자가 있으면 모순
    assert any("모순" in p for p in validate_approval(bad, PLAN))
    na = good() | {"official_scoring_status": "not_affected_confirmed"}
    assert len(validate_approval(na, PLAN)) >= 4


def test_load_approval_missing_or_unreadable(tmp_path):
    assert "승인 기록 파일이 없음" in load_approval(None, PLAN)[1][0]
    p = tmp_path / "a.json"
    p.write_text("{not json", encoding="utf-8")
    assert "읽을 수 없음" in load_approval(p, PLAN)[1][0]
    p.write_text(json.dumps(good()), encoding="utf-8")
    a, probs = load_approval(p, PLAN)
    assert probs == [] and a["approved_by"] == "a"
