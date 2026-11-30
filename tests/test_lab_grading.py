import dataclasses

import pytest
from lab_helpers import cfg, no_network  # noqa: F401

from brag.evaluate.lab.adapters.mock import MockAdapter
from brag.evaluate.lab.config import MockProfile
from brag.evaluate.lab.contracts import (
    AdapterResponse,
    ErrorType,
    GoldItem,
    Outcome,
    PublicQuestion,
)
from brag.evaluate.lab.exam import build_exam
from brag.evaluate.lab.grading import grade_failure, grade_response

GOLD = GoldItem("Q1", True, "37단위", ("K-1234", "37단위"), ("D#p1",))
NOGOLD = GoldItem("Q2", False, None, (), ())


def R(answer="", refused=False, cites=("D#p1",)):
    return AdapterResponse(answer=answer, refused=refused, citations=list(cites))


def test_correct():
    g = grade_response(0, "Q1", GOLD, R("최종답: 37단위\n설명: K-1234 -> 37단위"))
    assert (g.outcome, g.error_type, g.evidence_ok) == (Outcome.CORRECT, None, True)


def test_partial_missing_facts():
    g = grade_response(0, "Q1", GOLD, R("최종답: 37단위\n설명: 생략"))
    assert (g.outcome, g.error_type) == (Outcome.PARTIAL, ErrorType.PARTIAL_ANSWER)


def test_wrong():
    g = grade_response(0, "Q1", GOLD, R("최종답: 38단위\n설명: K-1234 -> 38단위"))
    assert (g.outcome, g.error_type) == (Outcome.WRONG, ErrorType.WRONG_ANSWER)


def test_substring_is_not_enough():
    # 정답 문자열이 설명에만 우연히 포함돼도 최종답이 틀리면 정답이 아니다
    g = grade_response(0, "Q1", GOLD, R("최종답: 99단위\n설명: K-1234 37단위 아님"))
    assert g.outcome != Outcome.CORRECT


def test_review_required_when_unparseable():
    g = grade_response(0, "Q1", GOLD, R("대략 37단위 같습니다"))
    assert g.outcome == Outcome.REVIEW_REQUIRED


def test_ambiguous_multiple_finals_go_to_review():
    g = grade_response(0, "Q1", GOLD, R("최종답: 37단위\n최종답: 1단위\n설명: K-1234 37단위"))
    assert g.outcome == Outcome.REVIEW_REQUIRED


def test_correct_refusal_and_false_refusal_and_unsupported():
    ok = grade_response(0, "Q2", NOGOLD, R("거부", refused=True, cites=()))
    assert ok.outcome == Outcome.CORRECT and ok.note == "correct_refusal" and ok.error_type is None
    fr = grade_response(0, "Q1", GOLD, R("거부", refused=True))
    assert (fr.outcome, fr.error_type) == (Outcome.WRONG, ErrorType.FALSE_REFUSAL)
    un = grade_response(0, "Q2", NOGOLD, R("최종답: 1단위"))
    assert (un.outcome, un.error_type) == (Outcome.WRONG, ErrorType.UNSUPPORTED_ANSWER)


def test_evidence_mismatch_is_separate_from_answer_correctness():
    g = grade_response(0, "Q1", GOLD, R("최종답: 37단위\n설명: K-1234 -> 37단위", cites=("X#p9",)))
    assert g.outcome == Outcome.CORRECT and g.error_type == ErrorType.EVIDENCE_MISMATCH
    assert g.evidence_ok is False


def test_error_and_timeout():
    e = grade_failure(0, "Q1", GOLD, False, "x")
    t = grade_failure(0, "Q1", GOLD, True, "x")
    assert (e.outcome, e.error_type) == (Outcome.ERROR, ErrorType.EXECUTION_ERROR)
    assert (t.outcome, t.error_type) == (Outcome.TIMEOUT, ErrorType.TIMEOUT)


def test_mock_solves_all_categories_without_gold(tmp_path):
    """오류 주입 0 이면 모든 합성 문항을 규칙으로 풀어 채점기가 CORRECT 로 판정(응답·채점 독립)."""
    for seed in (1, 2, 3):
        c = cfg(seed=seed)
        items, golds = build_exam(c, 0)
        ad = MockAdapter(c.mock, c.seed)
        for it, g in zip(items, golds, strict=True):
            q = PublicQuestion(it.qid, it.question, 0)
            gr = grade_response(0, it.qid, g, ad.answer(q, 0))
            assert gr.outcome == Outcome.CORRECT and gr.error_type is None, (it.category, gr)


def test_public_question_has_no_gold_fields():
    names = {f.name for f in dataclasses.fields(PublicQuestion)}
    assert names == {"qid", "question", "round_index"}


def _expected_for(kind, gold):
    """주입 종류별 기대 결과를 채점기·Mock 과 무관하게 정의(독립 oracle)."""
    if not gold.answerable:
        return {  # 근거 없음 문항
            "wrong": (Outcome.WRONG, ErrorType.UNSUPPORTED_ANSWER),
            "unsupported": (Outcome.WRONG, ErrorType.UNSUPPORTED_ANSWER),
        }.get(kind, (Outcome.CORRECT, None))
    return {
        "partial": (Outcome.PARTIAL, ErrorType.PARTIAL_ANSWER),
        "wrong": (Outcome.WRONG, ErrorType.WRONG_ANSWER),
        "false_refusal": (Outcome.WRONG, ErrorType.FALSE_REFUSAL),
        "evidence_mismatch": (Outcome.CORRECT, ErrorType.EVIDENCE_MISMATCH),
        "review": (Outcome.REVIEW_REQUIRED, ErrorType.REVIEW_REQUIRED),
    }.get(kind, (Outcome.CORRECT, None))  # unsupported 는 답변 가능 문항에 해당 없음 → 정상


@pytest.mark.parametrize(
    "kind", ["partial", "wrong", "false_refusal", "unsupported", "evidence_mismatch", "review"]
)
def test_injection_kinds_produce_exact_outcomes(kind):
    prof = dataclasses.replace(MockProfile(0, 0, 0, 0, 0, 0), **{kind: 100})
    c = cfg(seed=4, mock=prof)
    items, golds = build_exam(c, 0)
    ad = MockAdapter(c.mock, c.seed)
    seen = set()
    for it, g in zip(items, golds, strict=True):
        q = PublicQuestion(it.qid, it.question, 0)
        gr = grade_response(0, it.qid, g, ad.answer(q, 0))
        assert (gr.outcome, gr.error_type) == _expected_for(kind, g), (kind, it.category, gr)
        seen.add(gr.outcome)
    assert len(seen) >= 1


def test_wrong_citation_is_detected_independently():
    """근거만 틀린 응답: 답은 맞지만 evidence_ok=False, 과다/부족 인용도 불일치."""
    ans = "최종답: 37단위\n설명: K-1234 37단위"
    for cites in (["X#p9"], [], ["D#p1", "D#p2"], ["D#p2"]):
        g = grade_response(0, "Q1", GOLD, R(ans, cites=cites))
        assert g.outcome == Outcome.CORRECT and g.error_type == ErrorType.EVIDENCE_MISMATCH
        assert g.evidence_ok is False
    ok = grade_response(0, "Q1", GOLD, R(ans, cites=["D#p1"]))
    assert ok.evidence_ok is True and ok.error_type is None


def test_negated_explanation_needs_review():
    g = grade_response(0, "Q1", GOLD, R("최종답: 37단위\n설명: K-1234 는 37단위 가 아님"))
    assert g.outcome == Outcome.REVIEW_REQUIRED


def test_mock_and_grader_do_not_share_code_with_generator():
    """응답기는 생성기·채점기·Gold 를 import 하지 않는다(독립 검증 가능성)."""
    import ast
    import pathlib

    import brag.evaluate.lab.adapters.mock as m

    tree = ast.parse(pathlib.Path(m.__file__).read_text(encoding="utf-8"))
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            imported.add((n.module or "").lstrip(".") + "|" + ",".join(a.name for a in n.names))
        elif isinstance(n, ast.Import):
            imported.update(a.name for a in n.names)
    blob = " ".join(imported)
    for banned in ("exam", "grading", "storage", "GoldItem", "expected_value"):
        assert banned not in blob, banned
