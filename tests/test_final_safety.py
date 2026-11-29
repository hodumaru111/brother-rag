"""마지막 안전성 보완: #143/#144 arm 결정·E-03 비교 조건 명시·E-04 판정 기준(paired 통계·평가셋 상태·validated=False). API 호출 0."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from brag.config import load_config
from exp_day5 import eval_registry as reg
from exp_day5 import experiment_cli as xc
from exp_day5 import experiment_plan as ep
from exp_day5 import extra_facts as xf
from exp_day5 import paired_stats as ps
from exp_day5 import refusal_taxonomy as tx


@pytest.fixture(scope="module")
def lib():
    return ep.load_arm_library(load_config)


# ═════════════ #143/#144: 동치가 아니다 — #144 를 대표 후보로 선택 ═════════════
def test_issue143_is_not_an_arm_and_n_a144_states_it_was_chosen_not_merged_as_equivalent(lib):
    assert not any(
        "143" in n for n in lib
    )  # 현재 코드로는 #143 동작을 재현할 수 없어 arm 을 두지 않는다
    note = lib["n_a144"].notes
    assert "대표 후보로 선택" in note and "동치라서 합친 것이 아니다" in note
    assert "rows_pool_factor" in note and "order_rows" in note and "companion" in note
    assert "≡" not in note
    assert "동치가 아니다" in lib["v16"].notes


def test_the_code_paths_that_make_144_differ_from_143_exist_in_the_current_code():
    """#143→#144 사이 코드 변경(행 후보 풀 ×3·질문 관련도 행 정렬)이 현재 main 에 있고 rows_quota 로 켜진다 — 그래서 동치 주장을 하지 않는다."""
    from brag.reason.select import Selector

    assert "question" in inspect.signature(Selector.order_rows).parameters  # #144 에서 추가된 인자
    src = (Path(__file__).resolve().parents[1] / "src/brag/pipeline.py").read_text(encoding="utf-8")
    assert 'self.rows_pool_factor = 3 if sl.get("rows_quota") else 1' in src
    cfg = load_config(ep.CFG_BGE_V16)
    assert cfg["optimization"]["selector"]["rows_quota"] is True  # bge_v16 은 두 경로를 모두 켠다
    assert (
        cfg["api"]["companion_footnotes"] is True
    )  # 해석된 설정 차이는 하나(#143 평가는 하네스에서 하드코딩)


# ═════════════ E-03: 비교 조건 명시 ═════════════
def test_e03_arms_declare_what_they_are_and_are_not(lib):
    d1 = lib["e03_v7_d1"]
    assert d1.fidelity == "data-unified-comparison"
    assert "Day-2 당시 실제 운영 V7" in d1.notes and "아니다" in d1.notes
    assert lib["e03_lean_d1"].fidelity == "data-unified-comparison"
    ladder = (n for n in lib if n.startswith(("e03_f_", "e03_r_")))
    assert all(lib[n].fidelity == "data-unified-comparison" for n in ladder)
    page = lib["e03_v7_page"]
    assert page.fidelity == "historical-reproduction-candidate"
    assert (
        "현재 main 코드 위에서의 설정 재현" in page.notes
        and "Day-2 점수의 재현이 아니다" in page.notes
    )
    assert lib["v16"].fidelity == "native" and lib["n_a144"].fidelity == "native"


def test_ladder_caveat_text():
    assert "개별 기술의 독립적인 인과효과를 확정하지 않는다" in xc.LADDER_CAVEAT
    assert "Day-2 당시 실제 운영 V7 의 재현이 아니다" in xc.LADDER_CAVEAT
    assert (
        "결합 arm 을 후속 실험으로 기록" in xc.LADDER_CAVEAT
    )  # 상호작용 검증은 필요할 때만 후속 실험 대상으로


def test_forward_and_reverse_ladders_are_both_kept(lib):
    assert {n for n in lib if n.startswith("e03_f_")} == {f"e03_f_{g}" for g, _ in ep.GROUPS}
    assert {n for n in lib if n.startswith("e03_r_")} == {f"e03_r_{g}" for g, _ in ep.GROUPS}


# ═════════════ E-04: 평가셋 상태·paired 통계·validated=False ═════════════
def test_no_ev36_is_diagnostic_only_and_unregistered_sets_default_to_diagnostic():
    st = reg.set_state("no_ev36")
    assert st["state"] == "DIAGNOSTIC" and "독립 검수 미완" in st["note"]
    assert "일반화를 주장하지 않는다" in st["claim"]
    assert reg.set_state("dev30")["state"] == "DEV"
    assert reg.set_state("some_new_set")["state"] == "DIAGNOSTIC"  # 등록 안 된 세트는 보수적으로


def test_plan_json_records_set_states_and_caveat(tmp_path):
    s = xc.Setup(
        {}, [], {}, {}, {"rows": [], "totals": {}}, {}, "h", {},
        set_states={"no_ev36": reg.set_state("no_ev36")},
    )  # fmt: skip
    doc = json.loads(
        xc.write_plan(tmp_path, s, mode="dry-run", name="p.json").read_text(encoding="utf-8")
    )
    assert doc["set_states"]["no_ev36"]["state"] == "DIAGNOSTIC" and doc["ladder_caveat"]


def test_report_lists_set_states_and_arm_fidelity(tmp_path, lib):
    states = {"dev30": reg.set_state("dev30"), "no_ev36": reg.set_state("no_ev36")}
    s = xc.Setup({"e03_v7_d1": lib["e03_v7_d1"]}, [], {}, {}, {}, {}, "h", {}, set_states=states)
    text = xc.write_report_md(tmp_path, {}, s, None).read_text(encoding="utf-8")
    assert "평가셋 상태" in text and "| no_ev36 | DIAGNOSTIC |" in text
    assert "data-unified-comparison" in text and "독립적인 인과효과를 확정하지 않는다" in text


def test_collapse_repeats_does_not_inflate_the_question_count():
    draws = [{"q1": 1.0, "q2": 0.0}, {"q1": 0.0, "q2": 0.0}, {"q1": 1.0}]
    c = ps.collapse_repeats(draws)
    assert set(c) == {"q1", "q2"} and c["q1"] == pytest.approx(2 / 3) and c["q2"] == 0.0
    base = {"q1": 0.0, "q2": 0.0, "q3": 0.0}
    r = ps.paired_compare(base, {q: 1.0 for q in base})
    assert r["n_questions"] == 3 and r["unit"] == "question"  # 표본 크기는 문항 수
    many = ps.collapse_repeats([{q: 1.0 for q in base}] * 50)
    assert ps.paired_compare(base, many)["n_questions"] == 3  # 50회 반복해도 3
    assert "분석 단위는 문항" in r["caveat"]


def test_paired_compare_table_bootstrap_and_sign_test_are_deterministic():
    base = {f"q{i}": 0.0 for i in range(10)}
    arm = {f"q{i}": (1.0 if i < 7 else 0.0) for i in range(10)}  # 7 개선, 3 동률
    r1, r2 = ps.paired_compare(base, arm, seed=1), ps.paired_compare(base, arm, seed=1)
    assert r1 == r2 and len(r1["improved"]) == 7 and r1["regressed"] == [] and r1["tied"] == 3
    assert r1["mean_diff"] == pytest.approx(0.7) and r1["bootstrap95"][0] > 0
    assert r1["sign_test_p"] == pytest.approx(2 / 2**7)  # 7 대 0 정확 양측
    assert "통계적 유의성이나 일반화의 증거로 쓰지 않는다" in r1["caveat"]


def test_paired_compare_cancelling_changes_show_regressions_and_a_zero_covering_interval():
    base = {"a": 1.0, "b": 0.0, "c": 1.0, "d": 0.0}
    arm = {"a": 0.0, "b": 1.0, "c": 0.0, "d": 1.0}  # 합계는 같고 문항별로는 2 개선·2 악화
    r = ps.paired_compare(base, arm)
    assert r["mean_diff"] == 0 and len(r["improved"]) == 2 and len(r["regressed"]) == 2
    assert (
        r["sign_test_p"] == 1.0 and r["bootstrap95"][0] < 0 < r["bootstrap95"][1]
    )  # 구간이 0 을 덮는다 → 우열 미확정
    lower = ps.paired_compare({"a": 1.0, "b": 1.0}, {"a": 0.0, "b": 0.0}, higher_is_better=False)
    assert len(lower["improved"]) == 2  # 부당 거부처럼 낮을수록 좋은 지표


def test_paired_compare_reports_questions_missing_on_one_side_instead_of_dropping_silently():
    r = ps.paired_compare({"a": 0.0, "b": 0.0}, {"a": 1.0, "c": 1.0})
    assert r["n_questions"] == 1 and r["only_in_base"] == ["b"] and r["only_in_arm"] == ["c"]
    empty = ps.paired_compare({}, {})
    assert empty["n_questions"] == 0 and empty["mean_diff"] is None and empty["sign_test_p"] == 1.0


def item(qid, answerable=True):
    return {
        "qid": qid,
        "question": "Q " + qid,
        "answerable": answerable,
        "key_facts": ["a"] if answerable else [],
    }


def rec(qid, status="answered", answer="a"):
    return {"qid": qid, "status": status, "answer": answer, "citations": []}


def test_paired_report_over_repeated_draws_uses_questions_as_units():
    items = {"a": item("a"), "b": item("b"), "n": item("n", answerable=False)}

    def table(scores, recs):
        return tx.taxonomy_table(items, recs, scores)

    refused = {
        "a": rec("a", "insufficient_evidence", ""),
        "b": rec("b"),
        "n": rec("n", "insufficient_evidence", ""),
    }
    base_draws = [table({"a": 0.0, "b": 1.0, "n": 1.0}, refused)] * 2
    answered_all = {"a": rec("a"), "b": rec("b"), "n": rec("n")}
    arm_draws = [
        table({"a": 1.0, "b": 1.0, "n": 0.0}, answered_all),  # 근거 없음 n 에 답함
        table(
            {"a": 1.0, "b": 1.0, "n": 1.0},
            {**answered_all, "n": rec("n", "insufficient_evidence", "")},
        ),
    ]
    out = ps.paired_report(base_draws, arm_draws)
    assert out["n_base_draws"] == 2 and out["n_arm_draws"] == 2
    assert out["unjust_refusal"]["n_questions"] == 3  # 회차 4개 · 문항 3개 → n = 3
    assert out["unjust_refusal"]["improved"] == ["a"]  # a 의 부당 거부가 사라짐(낮을수록 좋음)
    assert out["false_answer"]["mean_diff"] == pytest.approx(
        0.5 / 3
    )  # n 만 2회차 중 1회 근거 없는 답변 → 문항 평균
    assert set(out) >= {
        "unjust_refusal",
        "false_answer",
        "normal_answer",
        "partial_answer",
        "answer_score",
        "caveat",
    }


def test_interpretation_limit_says_wilson_is_a_reference_and_repeats_are_not_independent():
    t = tx.taxonomy_table({"a": item("a")}, {"a": rec("a")}, {"a": 1.0})
    lim = t["interpretation_limit"]
    assert (
        "참고 기준" in lim
        and "통계적 유의성 검정이 아니다" in lim
        and "반복 회차는 독립 문항이 아니다" in lim
    )


def test_extra_facts_stays_unvalidated_and_never_touches_answer_scores():
    scores = {"q": 1.0}
    rep = xf.extra_facts_report(
        {"q": item("q")},
        {"q": rec("q", answer="값은 5mm 입니다.")},
        lambda c: None,
        answer_scores=scores,
    )
    assert (
        rep["validated"] is False and "환각 점수 아님" in rep["note"] and "후보로만" in rep["note"]
    )
    assert scores == {"q": 1.0} and "validated=False" in (xf.__doc__ or "")


def test_estimate_rows_break_chat_calls_down_by_stage():
    cfgs = {
        "lean": {"max_retries": 1, "optimization": {"rewrite": {"enabled": True}}},
        "v7": {
            "max_retries": 1,
            "optimization": {
                "rewrite": {"enabled": True},
                "llm_rerank": {"enabled": True},
                "verify": {"enabled": True},
            },
        },
    }
    items = {"s": {f"q{i}": {"answerable": True} for i in range(3)}}
    entries = [
        ep.PlanEntry("lean", "s", ("q0", "q1", "q2"), 1),
        ep.PlanEntry("v7", "s", ("q0", "q1"), 1),
    ]
    lean, v7 = ep.estimate_plan(entries, cfgs, items)["rows"]
    assert lean["chat_by_stage_typical"] == {"rewrite": 3, "rerank": 0, "generate": 3, "verify": 0}
    assert v7["chat_by_stage_typical"] == {"rewrite": 2, "rerank": 2, "generate": 2, "verify": 2}
    assert sum(lean["chat_by_stage_typical"].values()) == lean["chat_calls_typical"]
