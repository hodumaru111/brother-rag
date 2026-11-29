"""E-04 준비: 거부 정책 분류·정책 암 비교(refusal_taxonomy), 추가 주장 진단(extra_facts, D-07), 평가셋 상태·Blind Holdout 게이트·근거 없음 재고(eval_registry).
합성 fixture·Mock 판정기만 — API 호출 0."""

from __future__ import annotations

import json

import pytest

from exp_day5 import eval_registry as reg
from exp_day5 import extra_facts as xf
from exp_day5 import refusal_taxonomy as tx


def item(qid="q1", answerable=True, facts=("alpha",)):
    return {
        "qid": qid,
        "question": "Q " + qid,
        "answerable": answerable,
        "key_facts": list(facts) if answerable else [],
    }


def rec(qid="q1", status="answered", answer="alpha", citations=("c1",)):
    return {"qid": qid, "status": status, "answer": answer, "citations": list(citations)}


# ═════════════ refusal_taxonomy ═════════════
def test_classify_every_category():
    a, n = item(), item("n1", answerable=False)
    assert tx.classify(a, rec(), 1.0)["category"] == "normal_answer"
    assert tx.classify(a, rec(), 0.5)["category"] == "partial_answer"
    assert tx.classify(a, rec(), 0.0)["category"] == "wrong_answer"
    assert (
        tx.classify(a, rec(status="insufficient_evidence", answer=""), 0.0)["category"]
        == "unjust_refusal"
    )
    assert (
        tx.classify(n, rec("n1", status="insufficient_evidence", answer=""), 1.0)["category"]
        == "normal_refusal"
    )
    assert tx.classify(n, rec("n1"), 0.0)["category"] == "ungrounded_answer"  # False Answer
    for st in ("timeout", "generation_error", "retrieval_error"):
        assert tx.classify(a, rec(status=st), 0.0)["category"] == "system_failure"
        assert tx.classify(n, rec("n1", status=st), 0.0)["category"] == "system_failure"
    assert tx.classify(a, rec(), None)["category"] == "unscored"  # 채점 실패는 모델 오답이 아니다


def test_markers_partial_confirmed_negative_and_tri_state():
    partial = rec(answer="수동 급지는 지원합니다만, 여러 장 동시 적재는 확인되지 않습니다.")
    c = tx.classify(
        item(),
        partial,
        0.5,
        trace={
            "reason": {
                "states": {"A|0": "TRUE:stated", "B|0": "UNKNOWN:dash", "C|0": "UNKNOWN:no_cell"}
            }
        },
    )
    assert c["not_found_phrase"] and c["negative_claim"] is True
    assert c["tri_state"] == {"TRUE": 1, "UNKNOWN": 2}
    only_nf = tx.classify(item(), rec(answer="해당 정보는 확인되지 않습니다."), 0.0)
    assert only_nf["not_found_phrase"] and not only_nf["partial_confirmed"]
    assert (
        tx.classify(item(), rec(answer="값은 5mm 입니다."), 1.0)["tri_state"] is None
    )  # trace 없으면 판단하지 않는다


def test_supported_negation_counts_only_negative_gold_facts():
    neg = item(facts=("이 모델은 팩스를 지원하지 않는다",))
    assert tx.key_fact_is_negative(neg) and not tx.key_fact_is_negative(item())
    assert tx.classify(neg, rec(answer="지원하지 않습니다"), 1.0)["supported_negation"] == "correct"
    assert tx.classify(neg, rec(answer="지원합니다"), 0.0)["supported_negation"] == "wrong"
    assert (
        tx.classify(neg, rec(status="insufficient_evidence", answer=""), 0.0)["supported_negation"]
        == "missed_by_refusal"
    )
    assert "supported_negation" not in tx.classify(item(), rec(), 1.0)  # 일반 문항은 대상 아님


def test_scope_sidecar_gives_policy_match_only_when_labelled():
    c = tx.classify(item(), rec(), 0.5, scope="partial")
    assert c["expected"] == "partial_answer" and c["policy_match"] is True
    assert tx.classify(item(), rec(), 0.0, scope="complete")["policy_match"] is False
    n = item("n", answerable=False)
    assert (
        tx.classify(
            n, rec("n", status="insufficient_evidence", answer=""), 1.0, scope="nonexistent_spec"
        )["policy_match"]
        is True
    )
    assert "policy_match" not in tx.classify(item(), rec(), 1.0)  # 라벨 없으면 판정하지 않는다
    assert tx.classify(item(), rec(), 1.0, scope="unknown_scope")["policy_match"] is None


def table(scores, recs, items=None):
    items = items or {"q1": item(), "q2": item("q2"), "n1": item("n1", answerable=False)}
    return tx.taxonomy_table(items, recs, scores)


def test_table_counts_rates_wilson_and_missing_are_not_dropped():
    recs = {"q1": rec(), "n1": rec("n1")}  # q2 누락
    t = table({"q1": 1.0, "n1": 0.0}, recs)
    assert t["missing"] == ["q2"] and t["n"] == 2
    assert t["counts"]["normal_answer"] == 1 and t["counts"]["ungrounded_answer"] == 1
    fa = t["rates"]["false_answer_rate"]
    assert (fa["k"], fa["n"], fa["rate"]) == (1, 1, 1.0) and fa["wilson95"][
        0
    ] < 0.5  # 표본 1 의 구간은 넓다
    assert "5%↔15%" in t["interpretation_limit"]


def test_policy_compare_reports_flips_and_cancelling_changes():
    items = {"a": item("a"), "b": item("b"), "n": item("n", answerable=False)}
    base = table(
        {"a": 0.0, "b": 1.0, "n": 1.0},
        {
            "a": rec("a", status="insufficient_evidence", answer=""),
            "b": rec("b"),
            "n": rec("n", status="insufficient_evidence", answer=""),
        },
        items,
    )
    arm = table(
        {"a": 1.0, "b": 0.0, "n": 0.0},
        {"a": rec("a"), "b": rec("b", answer="x"), "n": rec("n")},
        items,
    )
    cmp_ = tx.policy_compare(base, arm)
    assert cmp_["improved"] == ["a"] and set(cmp_["regressed"]) == {
        "b",
        "n",
    }  # 합계가 같아도 상쇄를 드러낸다
    assert cmp_["false_answer_delta"] == 1 and cmp_["unjust_refusal_delta"] == -1
    assert cmp_["flips"]["unjust_refusal→normal_answer"] == 1


def test_taxonomy_cli_free_function_names_exist():
    assert set(tx.CATEGORIES) >= {
        "normal_answer",
        "partial_answer",
        "unjust_refusal",
        "normal_refusal",
        "ungrounded_answer",
    }


# ═════════════ extra_facts (D-07) ═════════════
TEXTS = {
    "c1": "최대 인쇄 속도는 흑백 30ppm 입니다. 급지 용량은 250매 입니다.",
    "c2": "모델 MFC-L2805DW 의 무게는 12.5kg 입니다.",
}


def ct(cid):
    return TEXTS.get(cid)


def test_extract_claims_numbers_units_models_and_unverifiable_sentences():
    claims, unv = xf.extract_claims(
        "MFC-L2805DW 는 흑백 30ppm 이고 1,000매를 넣을 수 있습니다 [laser_ko p.12]. 조용합니다."
    )
    kinds = {(c.kind, c.key) for c in claims}
    assert (
        ("model_code", "MFC-L2805DW") in kinds
        and ("number_unit", "30.0|ppm") in kinds
        and ("number_unit", "1000.0|매") in kinds
    )
    assert unv == 1  # '조용합니다.' 는 확인 가능한 토큰이 없다
    assert xf.strip_citations("값 [a b]") == "값 "


def test_required_facts_are_not_extra_claims():
    c = xf.extract_claims("속도는 30ppm 입니다.")[0][0]
    assert xf.required_covered(c, ["흑백 30 ppm"]) and not xf.required_covered(c, ["급지 250매"])


def test_check_claim_supported_unsupported_conflicting_not_evaluable():
    claims = {
        c.text: c
        for c in xf.extract_claims(
            "흑백 30ppm. 흑백 45ppm. 무게는 99kg. 배터리는 77kg. MFC-L9999DW."
        )[0]
    }
    texts = [TEXTS["c1"], TEXTS["c2"]]
    assert xf.check_claim(claims["30ppm"], texts) == "supported"
    assert (
        xf.check_claim(claims["45ppm"], texts) == "conflicting"
    )  # 같은 앞 문맥(흑백)·같은 단위의 다른 값
    assert (
        xf.check_claim(claims["99kg"], texts) == "conflicting"
    )  # 같은 속성(무게)의 다른 값(12.5kg)
    assert (
        xf.check_claim(claims["77kg"], texts) == "unsupported"
    )  # 같은 단위지만 앞 문맥이 다르다 → 근거 없음 후보
    assert xf.check_claim(claims["MFC-L9999DW"], texts) == "unsupported"
    assert xf.check_claim(claims["30ppm"], []) == "not_evaluable"  # 인용 본문 없음


def test_analyze_record_skips_required_values_and_non_answers():
    it = item(facts=("최대 인쇄 속도 흑백 30ppm",))
    r = rec(answer="속도는 흑백 30ppm 이고 급지는 250매, 무게는 99kg 입니다.", citations=("c1",))
    a = xf.analyze_record(it, r, ct)
    assert a["evaluated"] and a["counts"] == {
        "supported": 1,
        "unsupported": 1,
        "conflicting": 0,
        "not_evaluable": 0,
    }
    assert {c["claim"]: c["label"] for c in a["claims"]} == {
        "250매": "supported",
        "99kg": "unsupported",
    }  # 30ppm 은 필수 사실이라 제외
    assert (
        xf.analyze_record(it, rec(status="insufficient_evidence", answer=""), ct)["evaluated"]
        is False
    )


def test_mock_judge_only_reviews_flagged_claims_and_marks_unvalidated():
    it = item(facts=("x",))
    r = rec(answer="무게는 99kg, 흑백 45ppm, 급지 250매.", citations=("c1", "c2"))
    seen = []

    def judge(claim, texts):
        seen.append(claim.text)
        return {"99kg": "unknown", "45ppm": "supported"}.get(claim.text, "garbage")

    a = xf.analyze_record(it, r, ct, judge=judge)
    labels = {c["claim"]: (c["label"], c["method"]) for c in a["claims"]}
    assert sorted(seen) == ["45ppm", "99kg"]  # 이미 supported 인 250매는 판정기에 보내지 않는다
    assert labels["99kg"] == ("not_evaluable", "judge(unvalidated)")
    assert labels["45ppm"] == ("supported", "judge(unvalidated)")
    assert labels["250매"] == ("supported", "deterministic")
    bad = xf.apply_judge(xf.extract_claims("99kg")[0][0], [], "unsupported", lambda c, t: "garbage")
    assert bad == (
        "not_evaluable",
        "judge(unvalidated):invalid_output",
    )  # 잘못된 출력은 확정 판정이 아니다


def test_report_does_not_change_answer_scores_and_is_marked_unvalidated():
    items = {"q1": item(facts=("흑백 30ppm",))}
    recs = {"q1": rec(answer="흑백 30ppm 이고 99kg 입니다.", citations=("c1",))}
    scores = {"q1": 1.0}
    rep = xf.extra_facts_report(items, recs, ct, answer_scores=scores)
    assert rep["validated"] is False and "환각 점수 아님" in rep["note"]
    assert rep["required_answer_mean"] == 1.0 and scores == {"q1": 1.0}  # 필수 사실 점수는 그대로
    assert (
        rep["n_answers_flagged"] == 1
        and rep["claims"]["unsupported"] == 1
        and rep["n_answers_evaluated"] == 1
    )


# ═════════════ eval_registry ═════════════
def test_all_existing_sets_are_dev_and_never_claim_generalization(tmp_path):
    cls = reg.classify_existing()
    assert cls and {v["state"] for v in cls.values()} == {"DEV"}
    assert all("일반화" in v["claim"] for v in cls.values()) and reg.all_sets_exposed(
        v["state"] for v in cls.values()
    )
    assert set(reg.STATES) == {"DEV", "DIAGNOSTIC", "HOLDOUT_DRAFT", "SEALED_HOLDOUT"}


def test_sealed_holdout_is_blocked_without_a_manifest():
    g = reg.holdout_gate(None)
    assert g["sealed"] == "BLOCKED" and g["state"] == "DIAGNOSTIC" and g["sealed_blocked"]
    assert reg.holdout_gate({})["sealed"] == "BLOCKED"


H = "a" * 64


def manifest(**kw):
    m = {
        "name": "BH-A",
        "author": "indep-author",
        "reviewer": "indep-reviewer",
        "developers": ["dev1", "dev2"],
        "author_saw_model_output": False,
        "author_tuned_on_it": False,
        "cross_review_done": True,
        "frozen_hashes": {"questions": H, "gold": H, "rubric": H},
        "sealed_access_controlled": True,
        "exposure_count": 0,
    }
    m.update(kw)
    return m


def test_fully_independent_manifest_is_sealed():
    g = reg.holdout_gate(manifest())
    assert g["state"] == "SEALED_HOLDOUT" and g["sealed"] == "READY" and not g["sealed_blocked"]


@pytest.mark.parametrize(
    "change,missing_key",
    [
        ({"author": "dev1"}, "author_independent"),  # 개발자가 쓴 문항
        ({"reviewer": "indep-author"}, "reviewer_independent"),
        ({"reviewer": "dev2"}, "reviewer_independent"),
        ({"author_saw_model_output": True}, "author_saw_no_model_output"),
        ({"author_tuned_on_it": True}, "author_did_not_tune"),
        ({"cross_review_done": False}, "cross_review_done"),
        ({"frozen_hashes": {"questions": H}}, "hashes_frozen"),
        ({"sealed_access_controlled": False}, "sealed_access_controlled"),
        ({"exposure_count": 1}, "never_exposed"),
    ],
)
def test_any_unmet_independence_condition_blocks_sealed(change, missing_key):
    g = reg.holdout_gate(manifest(**change))
    assert g["sealed"] == "BLOCKED" and any(s.startswith(missing_key) for s in g["sealed_blocked"])
    assert g["state"] != "SEALED_HOLDOUT"


def test_author_who_tunes_with_gold_and_results_is_diagnostic_not_holdout():
    g = reg.holdout_gate(
        manifest(author="dev1", author_saw_model_output=True, author_tuned_on_it=True)
    )
    assert g["state"] == "DIAGNOSTIC" and "일반화를 주장하지 않는다" in g["claim"]
    draft = reg.holdout_gate(manifest(cross_review_done=False, frozen_hashes={}))
    assert (
        draft["state"] == "HOLDOUT_DRAFT" and draft["sealed"] == "BLOCKED"
    )  # 독립 작성자·검수자는 있으나 동결·교차 검수 전


def write_set(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return path


def test_no_evidence_inventory_dedupes_classifies_and_reports_bias(tmp_path):
    a = write_set(
        tmp_path / "a.jsonl",
        [
            {"qid": "A1", "question": "MFC-L2805DW 가격은 얼마인가요?", "answerable": False},
            {
                "qid": "A2",
                "question": "지금 내 프린터에 남은 잉크는 몇 mL인가요?",
                "answerable": False,
                "gold_status": "DRAFT_A",
            },
            {"qid": "A3", "question": "정답형 문항", "answerable": True},
        ],
    )
    b = write_set(
        tmp_path / "b.jsonl",
        [
            {
                "qid": "B1",
                "question": "MFC-L2805DW 가격은 얼마인가요?",
                "answerable": False,
            },  # 정확히 같은 문항
            {
                "qid": "B2",
                "question": "MFC-L2805DW 가격은 얼마입니까?",
                "answerable": False,
            },  # 근접 중복
            {"qid": "B3", "question": "HL-L2464DW는 언제 출시된 제품인가요?", "answerable": False},
        ],
    )
    bank = tmp_path / "X.bank.json"
    bank.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "item": {
                            "qid": "K1",
                            "question": "고객센터 전화번호를 알려 주세요",
                            "answerable": False,
                        }
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    exact = reg.no_evidence_inventory({"a": a, "b": b, "bank": bank}, near=1.01)
    merged = reg.no_evidence_inventory({"a": a, "b": b, "bank": bank}, near=0.6)
    assert (
        exact["n_rows"] == 6 and exact["n_unique"] == 5 and merged["n_unique"] == 4
    )  # 정확 중복만 / 근접 포함
    price = next(u for u in merged["items"] if "가격" in u["question"])
    assert price["topic"] == "price_sales" and len(price["sources"]) == 3
    topics = {u["topic"] for u in merged["items"]}
    assert {"price_sales", "live_state", "unlisted_spec", "service"} <= topics
    assert any(u["gold_status"] == "DRAFT_A" for u in merged["items"])
    assert "새 문항 작성 아님" in merged["note"]


def test_inventory_bias_warning_triggers_when_one_topic_dominates(tmp_path):
    rows = [
        {"qid": f"P{i}", "question": f"모델{i}번 제품의 가격과 할인 {i}", "answerable": False}
        for i in range(6)
    ]
    inv = reg.no_evidence_inventory({"p": write_set(tmp_path / "p.jsonl", rows)}, near=1.01)
    assert inv["top_topic_share"] == 1.0 and inv["bias_warning"] is True


def test_wilson_interval_shows_small_sample_limits():
    lo, hi = reg.wilson(5, 36)
    lo2, hi2 = reg.wilson(1, 36)
    assert (
        lo < 5 / 36 < hi and hi2 > lo
    )  # 36문항에서 14%(5건)와 3%(1건)의 구간이 겹친다 → 5%↔15% 판별 불가
    assert reg.wilson(0, 0) == (0.0, 1.0)


def test_write_unique_no_evidence_set_keeps_original_items_and_uniques_qids(tmp_path):
    a = write_set(
        tmp_path / "a.jsonl",
        [
            {
                "qid": "T1",
                "question": "가격은 얼마인가요?",
                "answerable": False,
                "category": "no_evidence",
            },
            {"qid": "T2", "question": "정답형", "answerable": True},
        ],
    )
    b = write_set(
        tmp_path / "b.jsonl",
        [
            {
                "qid": "T1",
                "question": "고객센터 전화번호를 알려 주세요",
                "answerable": False,
            },  # qid 충돌
            {
                "qid": "T9",
                "question": "가격은  얼마인가요?",
                "answerable": False,
            },  # 정규화 동일 → 합침
        ],
    )
    out = tmp_path / "out" / "ne.jsonl"
    assert reg.write_unique_no_evidence_set({"a": a, "b": b}, out) == 2
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["qid"] for r in rows] == ["T1", "b:T1"] and rows[0][
        "category"
    ] == "no_evidence"  # 원본 항목 그대로
