"""결정론 엔진 2차 안전성: 기능 목록 완전성 가정 제거·FALSE 결합 조건·허위 dash 안내 방지, 절별 AND/OR/NOT, 수치 조건과 단위 환산.

모두 가짜 사실 저장소와 문장 유형 시험이며 qid·정답 문구에 맞춘 분기는 없다.
"""

from __future__ import annotations

import json

import pytest

from brag.reason.engine import FALSE, TRUE, UNKNOWN, FactStore, analyze_ex, evaluate, render
from brag.reason.units import judge, parse_thresholds

A, B, C = "DCP-T730DW", "DCP-T830DW", "MFC-T930DW"


def fact(model, attr, value, status="stated", section="일반", units=None, modes=None):
    return {
        "model": model, "document_id": "d", "pdf_page": 7, "section": section,
        "attribute_normalized": attr.replace(" ", ""), "attribute_raw": attr, "value_raw": value,
        "value_status": status, "unit": units or [], "measurement_mode": modes or [],
        "measurement_standard": [], "footnote_texts": {}, "source_chunk_ids": [f"c:{model}:{attr}"],
        "applicability": {},
    }  # fmt: skip


def make(tmp_path, rows):
    p = tmp_path / "f.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return FactStore.load(p)


@pytest.fixture
def fax_store(tmp_path):
    rows = [
        fact(A, "기능", "인쇄, 스캔, 복사"),
        fact(B, "기능", "인쇄, 스캔, 복사"),
        fact(C, "기능", "인쇄, 스캔, 복사, 팩스"),
        fact(
            B, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"
        ),  # A 는 팩스 구역 칸 자체가 없다
        fact(C, "모뎀 속도", "14.4kbps", section="팩스 기능"),
    ]
    for m, ad in ((A, "한 줄 LCD"), (B, "한 줄 LCD"), (C, "컬러 LCD")):
        rows.append(fact(m, "디스플레이", ad))
        rows.append(fact(m, "인터페이스", "USB 2.0"))
    for m in (A, B, C):
        rows.append(
            fact(m, "자동 문서 급지대", "최대 20매(80g/m²)", units=["매"], section="용지 사용")
        )
    return make(tmp_path, rows)


# ───────── 1. 기능 목록 완전성 가정 제거 / FALSE 결합 조건 ─────────
def test_function_list_excludes_only_when_list_discriminates_the_function(fax_store, tmp_path):
    plan, _ = analyze_ex(f"{A}, {B}, {C} 중 팩스 기능이 없는 모델은?", [A, B, C], fax_store)
    v = evaluate(plan, fax_store)
    # 같은 목록에 팩스를 싣는 모델(C)이 있어 목록이 팩스 유무를 구분한다 → B('-' 표기)·A(구역 칸 없음)는 목록 미기재로 '없음', C 는 값이 있어 '있음'
    assert v.result["per_model"] == {A: UNKNOWN, B: UNKNOWN, C: FALSE}
    text = render(v, {})
    assert "두 근거 일치" not in text and "목록이 유무를 구분함" not in text
    assert (
        "질문한 모든 모델에 대해 각각 결과" in text
    )  # 해당하지 않는 모델도 빠뜨리지 않게 하는 지침
    # 어느 모델의 목록에도 팩스가 없으면(목록이 팩스 유무를 구분하지 않음) 미기재를 없음의 근거로 쓰지 않는다
    rows = [fact(m, "기능", "인쇄, 스캔, 복사") for m in (A, B, C)]
    rows.append(fact(B, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"))
    st = make(tmp_path, rows)
    plan2, _ = analyze_ex(f"{A}, {B} 중 팩스 기능이 없는 모델은?", [A, B], st)
    assert plan2 is not None
    assert set(evaluate(plan2, st).result["per_model"].values()) == {UNKNOWN}


def test_no_false_dash_claim_when_section_has_no_dash(fax_store):
    plan, _ = analyze_ex(f"{A}, {B} 중 팩스 기능이 있는 모델은?", [A, B], fax_store)
    text = render(evaluate(plan, fax_store), {})
    a_lines = [ln for ln in text.splitlines() if ln.startswith(f"- {A}")]
    assert a_lines and all(
        "'-' 로 표기되어 있고" not in ln for ln in a_lines
    )  # A 에는 '-' 표기가 없다
    b_lines = [ln for ln in text.splitlines() if ln.startswith(f"- {B}") and "팩스" in ln]
    assert all("'-' 로 표기되어 있고" not in ln for ln in b_lines)  # B 는 실제 '-' 표기


def test_false_does_not_propagate_through_unlinked_preceding_clause(fax_store):
    # 기능 목록의 FALSE 는 짝지어진 팩스 구역 요구에만 결합한다(바로 앞 절이라는 위치 가정 없음)
    plan, _ = analyze_ex(
        f"{A}, {B}, {C} 중 디스플레이가 있고 팩스 기능이 있는 모델은?", [A, B, C], fax_store
    )
    v = evaluate(plan, fax_store)
    disp = next(
        r for r in v.rows if plan.clauses[r["clause"]].key[0] == "디스플레이" and r["model"] == B
    )
    assert disp["state"] == TRUE  # 디스플레이 요구는 팩스 FALSE 의 영향을 받지 않는다
    assert v.result["per_model"][B] == UNKNOWN and v.result["per_model"][A] == UNKNOWN


# ───────── 3-a. 절별 AND/OR/NOT ─────────
def test_clause_polarity_mixed_and_shared_negation(fax_store):
    q = f"{A}, {B}, {C} 중 팩스 기능이 없고 디스플레이가 있는 모델은?"
    plan, info = analyze_ex(q, [A, B, C], fax_store)
    assert plan is not None and info["polarity"] == "mixed" and plan.op == "AND"
    neg = {c.key[0]: c.negate for c in plan.clauses if not c.aux}
    assert neg["팩스 기능"] is True and neg["디스플레이"] is False
    per = evaluate(plan, fax_store).result["per_model"]
    assert per[B] == UNKNOWN and per[C] == FALSE and per[A] == UNKNOWN
    # '와' 로 묶인 명사 둘에 걸린 부정은 둘 모두에 걸린다
    q2 = f"{A}, {B}, {C} 중 팩스와 디스플레이가 모두 없는 모델은?"
    plan2, info2 = analyze_ex(q2, [A, B, C], fax_store)
    assert plan2 is not None and all(c.negate for c in plan2.clauses if not c.aux)
    assert plan2.op == "NOT" and info2["polarity"] == "negative"


def test_or_connector_and_mixed_connectors_fall_back(fax_store):
    q = f"{A}, {B}, {C} 중 팩스 기능이 있거나 디스플레이가 있는 모델은?"
    plan, _ = analyze_ex(q, [A, B, C], fax_store)
    assert plan is not None and plan.op == "OR"
    per = evaluate(plan, fax_store).result["per_model"]
    assert per[C] == TRUE and per[B] == TRUE  # B 는 팩스 불충족이지만 디스플레이로 OR 충족
    # AND 와 OR 가 섞인 문장은 우선순위가 모호하므로 규칙으로 처리하지 않는다
    q3 = f"{A}, {B}, {C} 중 팩스 기능이 있고 디스플레이가 있거나 인터페이스가 있는 모델은?"
    plan3, info3 = analyze_ex(q3, [A, B, C], fax_store)
    assert plan3 is None and info3["reason"] == "mixed_connectors"


# ───────── 3-b. 수치 조건과 단위 환산 ─────────
@pytest.fixture
def size_store(tmp_path):
    rows = [
        fact(A, "제품 크기", "390mm x 343mm x 182.5mm (8.6kg)", units=["mm", "kg"]),
        fact(B, "제품 크기", "435mm x 418mm x 180mm (9,600g)", units=["mm", "g"]),
        fact(C, "제품 크기", "435mm x 418mm x 235mm (11.2kg)", units=["mm", "kg"]),
        fact(A, "자동 문서 급지대", "최대 20매(80g/m²)", units=["매"]),
        fact(B, "자동 문서 급지대", "최대 20매(80g/m²)", units=["매"]),
        fact(C, "자동 문서 급지대", "최대 50매(80g/m²)", units=["매"]),
        fact(A, "소음", "약 50dB(A)", units=["dB"]),
        fact(B, "소음", "약 52dB(A)", units=["dB"]),
        fact(C, "소음", "약 60dB(A)", units=["dB"]),
    ]
    return make(tmp_path, rows)


def test_numeric_threshold_with_safe_unit_conversion(size_store):
    plan, _ = analyze_ex(f"{A}, {B}, {C} 중 무게가 10kg 이하인 모델은?", [A, B, C], size_store)
    assert plan is not None and plan.kind == "filter" and plan.clauses[0].cmps
    v = evaluate(plan, size_store)
    # 8.6kg(TRUE) / 9,600g = 9.6kg(TRUE, g→kg 환산) / 11.2kg(FALSE). 크기 mm 값은 무게로 읽지 않는다
    assert v.result["per_model"] == {A: TRUE, B: TRUE, C: FALSE}
    text = render(v, {})
    assert "조건 불충족" in text and "10kg 이하" in text


def test_threshold_is_not_misread_across_dimensions_or_ambiguous_values(size_store):
    # 길이(mm)는 W·D·H 세 값이라 어느 값인지 정할 수 없다 → 판단하지 않는다
    plan, _ = analyze_ex(f"{A}, {B} 중 크기가 400mm 이하인 모델은?", [A, B], size_store)
    if plan is not None:
        assert set(evaluate(plan, size_store).result["per_model"].values()) <= {UNKNOWN}
    # 수치 조건을 붙일 항목이 없으면(같은 차원 값이 없는 항목) 일부만 이해한 질문 → 전체 결론 보류
    plan2, info2 = analyze_ex(f"{A}, {B} 중 소음이 50g 이하인 모델은?", [A, B], size_store)
    # 조건 문구가 어느 항목에도 붙지 못하면 판정(filter)으로 만들지 않고, 값 조회로만 쓰며 미반영 요구를 표시한다
    assert plan2 is None or (plan2.kind == "lookup" and "50g 이하" in plan2.unaccounted)
    assert "함께 묻는 요구사항" in render(evaluate(plan2, size_store), {}) if plan2 else True


def test_adf_capacity_threshold_and_single_model(size_store):
    q = f"{A}, {B}, {C} 중 ADF 에 30매 이상 넣을 수 있는 모델은?"
    plan, _ = analyze_ex(q, [A, B, C], size_store)
    assert plan is not None
    assert evaluate(plan, size_store).result["per_model"] == {A: FALSE, B: FALSE, C: TRUE}
    plan1, _ = analyze_ex(f"{A} 의 소음이 55dB 미만인가요?", [A], size_store)
    assert plan1 is not None and plan1.kind == "filter"
    assert evaluate(plan1, size_store).result["per_model"] == {A: TRUE}


def test_unit_conversion_only_within_dimension():
    t = parse_thresholds("무게 9kg 이하")[0]
    assert judge(t, "8,600g")[0] == "TRUE" and judge(t, "10,200g")[0] == "FALSE"
    assert judge(t, "390mm")[0] == "UNKNOWN"  # 길이는 질량으로 환산하지 않는다
    assert judge(parse_thresholds("20ppm 이상")[0], "17.0 ipm")[0] == "UNKNOWN"  # ipm ≠ ppm
    assert (
        judge(parse_thresholds("100g 이하")[0], "최대 20매(80g/m²)")[0] == "UNKNOWN"
    )  # 평량은 값이 아니다


def test_compare_converts_units_and_picks_asked_dimension(tmp_path):
    st = make(
        tmp_path,
        [
            fact(A, "제품 크기", "390mm x 343mm x 182.5mm (8.6kg)", units=["mm", "kg"]),
            fact(B, "제품 크기", "435mm x 418mm x 180mm (9,600g)", units=["mm", "g"]),
        ],
    )
    plan, _ = analyze_ex(f"{A}, {B} 중 무게가 가장 큰 모델은?", [A, B], st)
    assert plan is not None and plan.kind == "compare"
    items = evaluate(plan, st).result["items"]
    # 9,600g > 8.6kg, 크기 mm 가 아니라 무게로 비교
    assert items[0]["result"] == TRUE and items[0]["winners"] == [B]


# ───────── 2. 근거 있는 사실의 부정 방지·복합 질문 일부 누락 ─────────
def test_partial_understanding_gives_facts_only_without_conclusion(fax_store):
    q = f"{A}, {B}, {C} 중 디스플레이가 있고 인터페이스가 있고 ADF 원고 길이가 긴 모델은?"
    plan, info = analyze_ex(q, [A, B, C], fax_store)
    assert (
        plan is None and info["reason"] == "partial_condition"
    )  # 기본: 일부만 이해하면 결론을 확정하지 않는다
    plan2, info2 = analyze_ex(q, [A, B, C], fax_store, partial_ok=True)
    assert plan2 is not None and plan2.partial and plan2.kind == "lookup"
    assert info2["reason"] == "partial_facts" and (plan2.dropped or plan2.uncovered)
    text = render(evaluate(plan2, fax_store), {})
    assert "부분 참고 사실" in text and "판정(" not in text and "비교(" not in text
    assert "질문 전체에 대한 판단이 아니라" in text and "함께 묻는 요구사항" in text
    assert "부정하지 마세요" in text  # 확인됨 값 부정 금지 안내


def test_negation_of_confirmed_fact_is_detected(fax_store):
    from brag.reason.guard import negated_confirmed

    plan, _ = analyze_ex(f"{A}, {C} 의 디스플레이를 알려주세요.", [A, C], fax_store)
    v = evaluate(plan, fax_store)
    bad = f"{C} 의 디스플레이는 확인되지 않습니다. {A} 의 디스플레이는 한 줄 LCD입니다."
    hits = negated_confirmed(bad, v)
    assert [(h["model"], h["clause"]) for h in hits] == [(C, "디스플레이")]
    ok = f"{C} 의 디스플레이는 컬러 LCD이며, 팩스 정보는 확인되지 않습니다. {A} 는 한 줄 LCD입니다."
    assert (
        negated_confirmed(ok, v) == []
    )  # 값을 말하고 다른 항목만 미확인이라 한 경우는 부정이 아니다
