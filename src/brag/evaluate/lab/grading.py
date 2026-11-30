"""결정론적 채점 (합성 문항 전용). Gold 는 이 모듈과 저장소만 사용한다.

규칙(문자열 포함 여부만으로 확정하지 않는다):
- 최종답은 '최종답:' 표지 뒤 값만 정규화 비교한다. 표지가 없으면 판정 불가 → REVIEW_REQUIRED.
- key_facts 는 '설명:' 구간의 토큰 단위 일치로 센다(부분 문자열 우연 일치 방지).
- 근거 부족 문항: 거부=CORRECT(correct_refusal), 답변=WRONG(unsupported_answer).
- 정답형 거부=WRONG(false_refusal).
- 값 일치 + 핵심 사실 일부 누락=PARTIAL, 최종답이 둘 이상이거나 표지가 없으면 REVIEW_REQUIRED.
- 근거(인용)는 gold 근거 집합과 **정확히 같을 때만** evidence_ok. 부족·초과·다른 passage 인용은
  답 정오와 별도로 evidence_mismatch 로 남긴다(초과 인용도 불일치로 본다).
- 설명에 부정 표현(`아님` 등)이 있으면 토큰 일치만으로 확정하지 않고 REVIEW_REQUIRED 로 둔다
  (의미 기반 채점이 아니라는 한계는 문서에 명시).
"""

from __future__ import annotations

import re
import unicodedata

from .contracts import AdapterResponse, ErrorType, GoldItem, Grade, Outcome

_FINAL = re.compile(r"^\s*최종답\s*:\s*(.+?)\s*$", re.M)
_EXPL = re.compile(r"^\s*설명\s*:\s*(.*)$", re.M | re.S)
_TOK = re.compile(r"[^\s,;()]+")
_NEG = ("아님", "아니다", "아닙니다", "아니며", "않음", "않는다", "않습니다", "없음", "틀림")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", s)).lower()


def _tokens(s: str) -> set[str]:
    return {_norm(t) for t in _TOK.findall(s)}


def grade_response(round_index: int, qid: str, gold: GoldItem, resp: AdapterResponse) -> Grade:
    def g(outcome, et, beh, vm=None, fc=0, ev=None, note=""):
        return Grade(qid, round_index, outcome, et, beh, vm, fc, len(gold.key_facts), ev, note)

    if not gold.answerable:
        if resp.refused:
            return g(Outcome.CORRECT, None, "refused", note="correct_refusal")
        return g(Outcome.WRONG, ErrorType.UNSUPPORTED_ANSWER, "answered", note="근거 없는 답변")
    if resp.refused:
        return g(Outcome.WRONG, ErrorType.FALSE_REFUSAL, "refused", note="부당 거부")

    finals = {_norm(x) for x in _FINAL.findall(resp.answer or "")}
    m = _FINAL.search(resp.answer or "")
    if len(finals) > 1:
        return g(
            Outcome.REVIEW_REQUIRED,
            ErrorType.REVIEW_REQUIRED,
            "answered",
            note="최종답이 둘 이상(모호)",
        )
    if not m:
        return g(
            Outcome.REVIEW_REQUIRED, ErrorType.REVIEW_REQUIRED, "answered", note="최종답 표지 없음"
        )
    value_ok = _norm(m.group(1)) == _norm(gold.expected_value or "")
    em = _EXPL.search(resp.answer)
    toks = _tokens(em.group(1)) if em else set()
    covered = sum(1 for f in gold.key_facts if _norm(f) in toks)
    total = len(gold.key_facts)
    ev_ok = set(gold.gold_evidence) == set(resp.citations)
    if value_ok and em and any(n in em.group(1) for n in _NEG):
        return g(
            Outcome.REVIEW_REQUIRED,
            ErrorType.REVIEW_REQUIRED,
            "answered",
            True,
            covered,
            ev_ok,
            "설명에 부정 표현: 의미 판정 불가",
        )

    if value_ok and covered == total:
        if ev_ok:
            return g(Outcome.CORRECT, None, "answered", True, covered, True)
        return g(
            Outcome.CORRECT,
            ErrorType.EVIDENCE_MISMATCH,
            "answered",
            True,
            covered,
            False,
            "답은 일치, 인용 근거 불일치",
        )
    if value_ok:
        return g(Outcome.PARTIAL, ErrorType.PARTIAL_ANSWER, "answered", True, covered, ev_ok)
    return g(Outcome.WRONG, ErrorType.WRONG_ANSWER, "answered", False, covered, ev_ok)


def grade_failure(round_index: int, qid: str, gold: GoldItem, timeout: bool, note: str) -> Grade:
    et = ErrorType.TIMEOUT if timeout else ErrorType.EXECUTION_ERROR
    return Grade(
        qid,
        round_index,
        Outcome.TIMEOUT if timeout else Outcome.ERROR,
        et,
        "none",
        None,
        0,
        len(gold.key_facts),
        None,
        note,
    )
