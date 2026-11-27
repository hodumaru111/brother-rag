"""CX(#142) 이식 옵션: 부분 답변 유지·근거 순서(First-Last)·v16_cx 프롬프트 — 기본은 기존 동작."""

from __future__ import annotations

from brag.generate.generator import is_not_found_only
from brag.generate.prompt import load_template
from brag.pipeline import order_first_last


def test_keep_partial_answer_keeps_confirmed_then_not_found_sentence():
    partial = "라벨은 수동 슬롯 유형에 포함되지만, 여러 장 적재는 확인되지 않습니다."
    assert is_not_found_only(partial) is True  # 기본: 기존 동작(거부로 바꿈)
    assert is_not_found_only(partial, keep_partial=True) is False  # 옵션: 부분 답변 유지


def test_keep_partial_never_turns_pure_refusal_into_answer():
    # 정상 거부(확인된 서술 없이 못 찾음뿐)는 옵션이 켜져도 거부로 남는다
    for text in (
        "설명서에서 확인되지 않습니다.",
        "해당 정보는 근거에서 확인되지 않습니다. 가격은 확인할 수 없습니다.",
        "요청하신 값은 찾을 수 없습니다.",
    ):
        assert is_not_found_only(text, keep_partial=True) is True
    assert is_not_found_only("DCP-T730DW 는 8.6kg 입니다.", keep_partial=True) is False


def test_order_first_last_only_reorders_and_is_identity_for_short_lists():
    ids = ["a", "b", "c", "d", "e"]
    assert order_first_last(ids) == ["a", "c", "d", "e", "b"]  # 1등 앞, 2등 뒤, 나머지 순서 유지
    assert sorted(order_first_last(ids)) == sorted(ids)  # 청크 집합 불변(ID·인용 보존)
    assert order_first_last(["a", "b"]) == ["a", "b"]
    assert order_first_last(["a"]) == ["a"]


def test_v16_cx_prompt_keeps_v16_contract_and_dedupes_cx_lines():
    cx, v16 = load_template("v16_cx"), load_template("v16")
    for ph in ("{models}", "{context}", "{question}"):
        assert ph in cx
    assert "INSUFFICIENT_EVIDENCE" in cx and "빠짐없이" in cx and "전체를 거부하지 말고" in cx
    assert (
        cx.count("근거 번호") <= v16.count("근거 번호") + 0
    )  # 근거 번호 지침을 중복 추가하지 않는다
    assert len(cx) - len(v16) < 400  # 지침 5줄 전체가 아니라 겹치지 않는 정책만 추가
    cx.format(models="M", context="C", question="Q {braces}")
