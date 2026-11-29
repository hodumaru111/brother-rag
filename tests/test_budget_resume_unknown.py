"""F-01(Codex 독립 검수 반례): 사용량 없는 응답으로 중단한 뒤 재시작해도 안전 중단이 유지된다. 합성 원장만 — API 호출 0.
반례 원본: final-review-20261129/test_resume_unknown_counterexample.py (수정 전 2건 모두 'DID NOT RAISE BudgetAbort')."""

from __future__ import annotations

import json

import pytest

from exp_day5.budget_guard import Budget, BudgetAbort


def opts(tmp_path, **kw):
    base = dict(
        max_chat_calls=5, max_judge_calls=5, max_embedding_calls=5, max_cost=1.0,
        in_price=0.1, out_price=0.5, emb_price=0.02,
        state_path=tmp_path / "state.json", ledger_path=tmp_path / "ledger.jsonl",
    )  # fmt: skip
    return base | kw


@pytest.mark.parametrize("kind", ["chat", "embedding"])
def test_zero_usage_stop_survives_process_restart(tmp_path, kind):
    first = Budget(**opts(tmp_path))
    cid = first.before_embedding(10) if kind == "embedding" else first.before_chat(10, 20)[1]
    first.end_call(cid, kind)  # 제공사가 사용량 없이 결과를 돌려줌
    assert first.usage_unavailable is True
    with pytest.raises(BudgetAbort):
        first.check_stop()
    resumed = Budget(**opts(tmp_path))
    assert resumed.calls[kind] == 1 and resumed.usage_unavailable is True
    with pytest.raises(BudgetAbort, match="사용량"):
        resumed.before_chat(10, 20)
    with pytest.raises(BudgetAbort, match="사용량"):
        resumed.before_embedding(10)


@pytest.mark.parametrize("kind", ["chat", "embedding"])
def test_stop_is_restored_from_the_ledger_alone_even_if_the_state_file_is_lost(tmp_path, kind):
    first = Budget(**opts(tmp_path))
    cid = first.before_embedding(10) if kind == "embedding" else first.before_chat(10, 20)[1]
    first.end_call(cid, kind)
    (tmp_path / "state.json").unlink()  # 상태 파일 유실
    with pytest.raises(BudgetAbort, match="사용량"):
        Budget(**opts(tmp_path)).before_chat(10, 20)


def test_legacy_end_rows_without_the_flag_are_still_detected_from_tokens(tmp_path):
    (tmp_path / "ledger.jsonl").write_text(
        "".join(
            json.dumps(r) + "\n"
            for r in (
                {"event": "start", "id": "c-0", "kind": "chat", "scope": "s", "worst_usd": 0.0},
                {
                    "event": "end",
                    "id": "c-0",
                    "in": 0,
                    "out": 0,
                    "tokens": 0,
                    "cost_usd": 0.0,
                },  # 플래그 없는 이전 형식
            )
        ),
        encoding="utf-8",
    )
    with pytest.raises(BudgetAbort, match="사용량"):
        Budget(**opts(tmp_path)).before_chat(10, 20)


def test_normal_usage_and_in_flight_unknown_calls_do_not_block_a_resume(tmp_path):
    first = Budget(**opts(tmp_path))
    cid = first.before_chat(10, 20)[1]
    first.end_call(cid, "chat", input_tokens=100, output_tokens=10)
    first.before_chat(
        10, 20
    )  # 응답 전에 끊긴 호출(end 없음) → UNKNOWN 으로 예약, 재개를 막지는 않는다(비용 예약으로 처리)
    resumed = Budget(**opts(tmp_path))
    assert resumed.usage_unavailable is False and resumed.unknown_usage_calls == 1
    resumed.before_chat(10, 20)  # 계속 가능
    ends = [
        json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [e["usage_unavailable"] for e in ends if e["event"] == "end"] == [False]
