"""질문 의도 ↔ 사실 항목 의미 일치 검증기(brag.reason.match)와 결정론 엔진 안전성 시험 — B 의 G1-b 에서 발견된 오분류 3유형과 일반화 사례.

특정 qid·질문 문구에 맞춘 분기가 아니라, 같은 기능 이름(ADF·팩스)이 있어도 묻는 속성 차원이 다르면 같은 항목으로 보지 않는지,
절차형 질문은 fallback 하는지, 정상 적용 사례는 그대로 적용되는지를 문장 유형으로 확인한다(가짜 사실 저장소).
"""

from __future__ import annotations

import json

import pytest

from brag.reason.engine import UNKNOWN, FactStore, analyze_ex, evaluate
from brag.reason.match import asked_dims, compatible, fact_dims, procedural_reason

T830, T930, T730 = "DCP-T830DW", "MFC-T930DW", "DCP-T730DW"


def fact(model, attr, value, status="stated", section="일반", modes=None, units=None):
    return {
        "model": model, "document_id": "bro_inkjet_t830", "pdf_page": 7, "section": section,
        "attribute_normalized": attr.replace(" ", ""), "attribute_raw": attr, "value_raw": value,
        "value_status": status, "unit": units or [], "measurement_mode": modes or [],
        "measurement_standard": [], "footnote_texts": {}, "source_chunk_ids": [f"c:{model}:{attr}"],
        "applicability": {},
    }  # fmt: skip


@pytest.fixture
def store(tmp_path):
    rows = []
    for m in (T730, T830, T930):
        rows += [
            fact(m, "자동 문서 급지대", "최대 20매(80g/m²)", units=["매"], section="용지 사용"),
            fact(
                m,
                "스캔 해상도",
                "광학: 최대 1,200 x 2,400 dpi (ADF: 최대 1,200 x 600 dpi)",
                units=["dpi"],
                section="컬러 스캔 기능",
            ),
            fact(m, "스캔 속도", "평판 스캐너 : 3.35초 / 4.38초", section="컬러 스캔 기능"),
            fact(m, "디스플레이", "한 줄 LCD(영문 16자)" if m != T930 else '1.8" 컬러 LCD(한글)'),
            fact(m, "복사 해상도", "1,200 x 2,400 dpi", units=["dpi"], section="컬러 복사 기능"),
        ]
    rows += [
        fact(T930, "모뎀 속도", "14.4kbps", section="팩스 기능"),
        fact(T830, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"),
    ]
    p = tmp_path / "facts.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return FactStore.load(p)


# ───────── 차원 추출·호환 ─────────
def test_dimension_cues_distinguish_capacity_extent_resolution():
    assert "extent" in asked_dims("ADF 에 넣을 수 있는 원고의 폭과 길이 범위는?")
    assert "resolution" in asked_dims("광학 해상도는 얼마인가요?")
    assert "capacity" in asked_dims("ADF 에 몇 장까지 넣을 수 있나요?")
    assert asked_dims("팩스 기능이 있는 모델은?") == set()
    adf = fact_dims("자동문서급지대", ["매"], "최대 20매(80g/m²)")
    assert adf == {"capacity"}
    assert not compatible(asked_dims("ADF 원고 폭과 길이는?"), adf)  # 유형 1: 폭·길이 ≠ 매수
    assert not compatible(asked_dims("광학 해상도는?"), adf)  # 유형 2: 해상도 ≠ 매수
    assert compatible(asked_dims("ADF 에 몇 장 넣을 수 있나요?"), adf)  # 정상 적용
    assert compatible(set(), adf)  # 묻는 차원이 없으면(지원 여부 등) 일치
    assert fact_dims("스캔해상도", ["dpi"], "") == {"resolution"}
    assert {"size", "weight"} <= fact_dims("제품크기", [], "390mm x 343mm (8.6kg)")


@pytest.mark.parametrize(
    "q,why",
    [
        (
            "팩스를 사용하지 않을 때 초기 설치에서 전화선은 어떻게 연결하나요?",
            "procedural",
        ),  # 유형 3: 조건부 설치 절차
        ("팩스를 사용하지 않는 경우 어느 단계를 건너뛰나요?", "procedural"),
        ("제품 설치 순서를 알려 주세요", "procedural"),
        ("브로슈어와 설명서의 소음 수치가 다른가요?", "cross_source"),
        ("DCP-T830DW 의 인쇄 속도는 얼마인가요?", None),
        ("팩스 기능을 지원하지 않는 모델은?", None),  # '지원하지 않는 모델' 은 절차가 아니다
    ],
)
def test_procedural_and_cross_source_fall_back(q, why):
    assert procedural_reason(q) == why


# ───────── 엔진: 오분류 3유형 + 일반화 ─────────
def test_type1_adf_extent_question_is_not_matched_to_adf_capacity(store):
    plan, info = analyze_ex(f"{T830} 의 ADF 에 넣을 수 있는 원고 폭과 길이 범위는?", [T830], store)
    assert plan is None and info["reason"] == "dim_mismatch" and "extent" in info["asked"]


def test_type2_optical_resolution_is_not_matched_to_adf_capacity(store):
    plan, info = analyze_ex(f"{T830} 의 ADF 를 쓸 때 광학 해상도는 얼마인가요?", [T830], store)
    # ADF 는 조건이고 해상도 항목이 없다면(별칭에 '광학 해상도' 단독 없음) ADF 매수 사실로 가지 않는다
    assert plan is None or all("자동문서급지대" not in c.key for c in plan.clauses)


def test_type3_conditional_install_procedure_is_not_a_display_fax_filter(store):
    q = f"{T830}, {T930} 중 팩스를 사용하지 않을 때 초기 설치에서 디스플레이는 어떻게 설정하나요?"
    plan, info = analyze_ex(q, [T830, T930], store)
    assert plan is None and info["reason"] == "procedural"


def test_partial_condition_does_not_conclude_filter(store):
    # 한쪽은 사실로 판단 가능(디스플레이), 다른 쪽(폭·길이)은 아님 → 판정을 확정하지 않고 fallback
    q = f"{T830}, {T930} 중 1.8인치 컬러 LCD 를 갖췄고 ADF 원고 폭이 넓은 모델은?"
    plan, info = analyze_ex(q, [T830, T930], store)
    assert plan is None and info["reason"] in ("partial_condition", "dim_mismatch")


def test_single_model_never_becomes_a_filter(store):
    plan, _ = analyze_ex(f"{T930} 중 팩스 모뎀 속도와 디스플레이는?", [T930], store)
    assert plan is None or plan.kind == "lookup"


def test_normal_cases_still_apply_with_three_states(store):
    plan, info = analyze_ex(
        f"{T830}, {T930} 의 팩스 모뎀 속도는 각각 얼마인가요?", [T830, T930], store
    )
    assert plan is not None and info["reason"] == "ok" and plan.kind == "lookup"
    v = evaluate(plan, store)
    st = {r["model"]: (r["state"], r["why"]) for r in v.rows}
    assert st[T830] == (UNKNOWN, "dash") and st[T930][0] == "TRUE"  # '-' 는 FALSE 가 아니라 UNKNOWN
    plan2, _ = analyze_ex(
        f"{T830}, {T930} 의 ADF 에 몇 장까지 넣을 수 있나요?", [T830, T930], store
    )
    assert (
        plan2 is not None and plan2.clauses[0].key[0] == "자동문서급지대"
    )  # 매수를 물으면 매수 사실에 매칭
    plan3, _ = analyze_ex(f"{T830}, {T930} 의 복사 해상도가 같은가요?", [T830, T930], store)
    assert plan3 is not None and plan3.kind == "compare"


def test_feature_clause_is_kept_in_compound_question_with_dimensional_clause(store):
    # '디스플레이 종류'(기능형)와 'ADF 용량'(매수)을 함께 묻는 복합 질문: 기능형 항목을 차원 불일치로 버리지 않는다
    plan, info = analyze_ex(
        f"{T830}, {T930} 의 디스플레이 종류와 ADF 용량(몇 매)을 알려주세요.", [T830, T930], store
    )
    assert plan is not None
    keys = {c.key[0] for c in plan.clauses if not c.aux}
    assert {"디스플레이", "자동문서급지대"} <= keys and not plan.dropped


# ───────── 공식 채점 강화(11/27 09:22) 반영: 기능 목록 기반 결론·자연어 안내·부분 근거 ─────────
@pytest.fixture
def store_fn(tmp_path):
    rows = [
        fact(T730, "기능", "인쇄, 스캔, 복사"),
        fact(T830, "기능", "인쇄, 스캔, 복사"),
        fact(T930, "기능", "인쇄, 스캔, 복사, 팩스"),
        fact(T730, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"),
        fact(T830, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"),
        fact(T930, "모뎀 속도", "14.4kbps", section="팩스 기능"),
        fact(T830, "Scan To 기능", "이미지, OCR, 이메일, 파일"),
        fact(T930, "Scan To 기능", "이미지, OCR, 이메일, 파일, USB 메모리"),
    ]
    p = tmp_path / "facts_fn.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return FactStore.load(p)


def test_function_list_exclusion_is_false_only_for_product_function_lists(store_fn):
    from brag.reason.engine import render

    plan, info = analyze_ex(
        f"{T730}, {T830}, {T930} 중 팩스 기능이 없는 모델을 모두 알려주세요.",
        [T730, T830, T930],
        store_fn,
    )
    assert plan is not None and info["polarity"] == "negative"
    v = evaluate(plan, store_fn)
    # 기능 목록(인쇄·스캔·복사)에 팩스가 없는 모델 = '없는 모델'(TRUE), 팩스가 있는 모델 = 아님(FALSE)
    assert v.result["per_model"] == {T730: "TRUE", T830: "TRUE", T930: "FALSE"}
    text = render(v, {})
    assert "해당 기능 없음" in text and "자연어 문장" in text and "전체를 거부하지 마세요" in text
    # 값 목록형(Scan To)의 미기재는 여전히 UNKNOWN — 기능 목록 예외가 번지지 않는다
    plan2, _ = analyze_ex(
        f"{T830}, {T930} 중 Scan To 기능에 USB 메모리가 포함된 모델은?", [T830, T930], store_fn
    )
    assert evaluate(plan2, store_fn).result["per_model"] == {T830: UNKNOWN, T930: "TRUE"}


def test_mobile_solution_alias_applies_value_term_over_models(tmp_path):
    rows = [
        fact(
            m,
            "모바일 솔루션",
            "Brother Mobile Connect, AirPrint, Mopria" if m != T730 else "AirPrint, Mopria",
        )
        for m in (T730, T830, T930)
    ]
    p = tmp_path / "f.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    st = FactStore.load(p)
    plan, info = analyze_ex(
        f"{T730}, {T830}, {T930} 중 Mopria 를 지원하는 모델은?", [T730, T830, T930], st
    )
    assert plan is not None and plan.kind == "filter" and plan.clauses[0].terms == ["Mopria"]
    assert set(evaluate(plan, st).result["per_model"].values()) == {"TRUE"}
