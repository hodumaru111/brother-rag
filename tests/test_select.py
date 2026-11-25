"""줄 단위 추출 선택 (brag.generate.select, optimization.context_select)."""

from __future__ import annotations

from brag.generate.select import GAP, select_lines, simple_tokenize

SPEC = "\n".join(
    [
        "사양",
        "전원",
        "소비 전력",
        "대기",
        "약 43 W",
        "최대 절전",
        "(HL-L2464DW/DCP-L2605DW)",
        "약 0.6 W",
        "(MFC-L2885DW/MFC-L2880DW)",
        "약 0.7 W",
        *[f"기타 항목 {i} 설명 문장입니다" for i in range(40)],
    ]
)


def test_short_text_is_unchanged():
    assert select_lines("짧은 본문", ["질문"], simple_tokenize, max_chars=100) == "짧은 본문"


def test_selects_relevant_rows_with_neighbors_within_budget():
    out = select_lines(SPEC, ["MFC-L2885DW 최대 절전 전력"], simple_tokenize, max_chars=160)
    assert len(out) <= 160 + 2 * len(GAP) + 2
    assert out.startswith("사양\n전원")  # 쪽 머리는 항상
    assert "(MFC-L2885DW/MFC-L2880DW)" in out and "약 0.7 W" in out  # 모델명 줄과 값 줄이 이어짐
    assert "기타 항목 39" not in out and GAP in out


def test_no_match_falls_back_to_head():
    out = select_lines(SPEC, ["토너 교체"], simple_tokenize, max_chars=30)
    assert out.startswith("사양") and len(out) <= 30


def test_lines_keep_original_order():
    out = select_lines(SPEC, ["약 0.7 W 대기"], simple_tokenize, max_chars=200)
    lines = [ln for ln in out.split("\n") if ln != GAP]
    src = [ln for ln in SPEC.split("\n")]
    assert [src.index(ln) for ln in lines] == sorted(src.index(ln) for ln in lines)
