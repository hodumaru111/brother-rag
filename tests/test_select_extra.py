"""요구 용어 coverage(term_coverage)·예외 조건 힌트(constraint_hint): 기본 꺼짐 보조 옵션의 안전 동작 시험."""

from __future__ import annotations

from brag.reason.constraints import constraint_block
from brag.reason.select import Selector
from brag.schemas import Chunk

M = "DCP-T830DW"


def ch(cid, text, title="설명서", models=(M,)):
    return Chunk.model_construct(
        chunk_id=cid, applicable_models=list(models), text=text, title=title, section_path=None
    )


def sel(**kw):
    s = Selector.__new__(Selector)
    s.term_coverage, s.max_term_add, s.max_term_df, s.min_term_rel = True, 2, 3, 0.4
    s.min_rel = 0.3
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_term_coverage_adds_candidate_only_when_question_term_is_missing_from_context():
    q = f"{M} 자동 양면 인쇄 용지 종류와 본드지 사용 가능 여부는?"
    ctx = [ch("c1", "자동 양면 인쇄 용지 종류는 일반 용지와 재생 용지입니다.")]
    cands = [
        ch("k1", "일반 용지를 사용합니다. 본드지는 사용하지 마십시오. 자동 양면 인쇄 용지"),
        ch("k2", "무관한 청소 방법"),
    ]
    add, info = sel().term_coverage_add(q, ctx, cands)
    assert [c.chunk_id for c in add] == ["k1"] and "본드지" in "".join(info["missing_terms"])
    # 용어가 이미 컨텍스트에 있으면 아무것도 더하지 않는다(기존 동작)
    ctx2 = ctx + [ch("c2", "본드지는 사용하지 마십시오.")]
    assert sel().term_coverage_add(q, ctx2, cands)[0] == []
    # 너무 흔한 용어(후보 다수에 존재)는 변별력이 없어 더하지 않는다
    many = [ch(f"x{i}", "본드지 자동 양면 인쇄 용지") for i in range(5)]
    assert sel().term_coverage_add(q, ctx, many)[0] == []
    # 후보에 없는 용어는 새 후보를 만들지 않는다
    assert sel().term_coverage_add(q, ctx, [ch("z", "관련 없는 문장")])[0] == []


def test_constraint_block_shows_only_relevant_exception_sentences_and_respects_model_scope():
    q = f"{M} 자동 양면 인쇄에 본드지를 써도 되나요?"
    chunks = [
        ch("a", "일반 용지를 사용합니다. 본드지는 사용하지 마십시오. 용지가 말리면 펴십시오."),
        ch("b", "다른 모델 문서: 본드지는 사용하지 마십시오.", models=("MFC-L2805DW",)),
        ch("c", "청소 방법: 부드러운 천으로 닦으십시오. 사용하지 마십시오(무관)."),
    ]
    block, items = constraint_block(q, chunks, [M])
    assert "본드지는 사용하지 마십시오" in block and [i["chunk_id"] for i in items] == ["a"]
    assert (
        constraint_block("무관한 질문입니다", chunks, [M])[0] == ""
    )  # 겹침이 낮으면 덧붙이지 않는다
