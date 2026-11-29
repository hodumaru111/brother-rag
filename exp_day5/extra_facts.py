"""추가 주장(필수 사실 밖) 점검 — D-07 의 별도 진단 지표. **기존 Answer 점수를 바꾸지 않는다.** API 호출 0(결정론; 판정기는 주입).

채점기(llm_grade.PROMPT)는 key_facts 밖 추가 설명의 정오를 보지 않는다("필수 사실에 없는 추가 설명의 정오는 채점하지 않는다").
공식이 추가 오답을 어떻게 다루는지는 미확인이므로 Answer 에 섞지 않고 다음 네 칸을 **따로** 보고한다.

| 칸 | 의미 |
|---|---|
| required | 필수 사실 정답률(기존 Answer 점수 그대로 전달) |
| unsupported | 인용 청크 본문에서 근거를 찾지 못한 추가 주장(= 근거 없는 추가 주장 **후보**) |
| conflicting | 같은 속성(같은 단위·같은 앞 문맥)의 다른 값이 인용 본문에 있음(= 근거와 충돌하는 추가 주장 **후보**) |
| not_evaluable | 판정 불가: 인용 본문이 없거나, 수치·모델 구조가 없어 결정론으로 확인할 수 없는 주장 |

한계(숨기지 않는다): 주장 추출은 숫자+단위·모델 코드만 본다(서술형 주장은 not_evaluable 의 문장 수로만 센다). 충돌은 '같은 앞 문맥의 다른 숫자'라는
보수적 휴리스틱이다. 이 모듈의 결과는 **검증되지 않은 진단 지표(validated=False)** 이며 확정적인 환각 점수가 아니다. 의미 판정(LLM 등)을 쓰려면
`judge` 를 주입하되, 그 결과도 method="judge(unvalidated)" 로 표시되고 사람 감사 표본과의 일치도 검증 전에는 확정으로 쓰지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .suff_audit import MODEL_CODE

UNITS = r"mm|cm|m|km|kg|g|kW|W|dB|dpi|ppm|ipm|mL|ml|L|매|장|쪽|페이지|%|℃|°C|초|분|시간|개|GB|MB|KB|인치|Hz|V|A|ℓ"
# 단위 뒤에 조사(매를·장은 …)가 붙는 것은 허용하고, 다른 낱말의 일부(개월·분기·장치·초과·용량)만 제외한다
NUM_UNIT = re.compile(rf"(\d[\d,]*(?:\.\d+)?)\s*({UNITS})(?![A-Za-z])(?!월|기|치|과|량)")
CITE = re.compile(r"\[[^\]]{0,80}\]")
SENT = re.compile(r"(?<=[.!?。])\s+|\n+")
LABELS = ("supported", "unsupported", "conflicting", "not_evaluable")
JUDGE_OK = {"supported", "conflict", "unknown"}


@dataclass(frozen=True)
class Claim:
    kind: str  # number_unit | model_code
    key: str  # 비교용 정규형: "20.0|mm" / "DCP-T830DW"
    text: str
    sentence: str
    left: str = ""  # 숫자 앞 문맥(공백 제거 마지막 2자) — 충돌 판정용
    unit: str = ""
    number: str = ""


def _num(s: str) -> str:
    return str(float(s.replace(",", "")))


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def strip_citations(answer: str) -> str:
    return CITE.sub("", answer or "")


def extract_claims(answer: str) -> tuple[list[Claim], int]:
    """(수치·모델 주장 목록, 확인 가능한 토큰이 없는 문장 수). 인용 표시([…])는 제거하고 본다."""
    claims: list[Claim] = []
    unverifiable = 0
    for sent in (x.strip() for x in SENT.split(strip_citations(answer)) if x.strip()):
        found = False
        for m in NUM_UNIT.finditer(sent):
            found = True
            left = compact(sent[max(0, m.start() - 8) : m.start()])[-2:]
            claims.append(
                Claim(
                    "number_unit",
                    f"{_num(m.group(1))}|{m.group(2)}",
                    m.group(0),
                    sent,
                    left,
                    m.group(2),
                    _num(m.group(1)),
                )
            )
        for m in MODEL_CODE.finditer(sent):
            found = True
            claims.append(Claim("model_code", m.group(0), m.group(0), sent))
        if not found:
            unverifiable += 1
    return claims, unverifiable


def required_covered(claim: Claim, key_facts: Iterable[str]) -> bool:
    """이 주장이 필수 사실(key_facts)이 이미 말하는 값이면 '추가' 주장이 아니다."""
    for kf in key_facts:
        if claim.kind == "model_code" and claim.key in kf:
            return True
        if claim.kind == "number_unit":
            for m in NUM_UNIT.finditer(kf):
                if f"{_num(m.group(1))}|{m.group(2)}" == claim.key:
                    return True
    return False


def _values_in(text: str) -> list[tuple[str, str, str]]:
    """청크 본문의 (앞 문맥, 단위, 숫자) 목록."""
    out = []
    for m in NUM_UNIT.finditer(text):
        out.append(
            (compact(text[max(0, m.start() - 8) : m.start()])[-2:], m.group(2), _num(m.group(1)))
        )
    return out


def check_claim(claim: Claim, texts: list[str]) -> str:
    """결정론 판정: supported | unsupported | conflicting | not_evaluable(인용 본문 없음)."""
    texts = [t for t in texts if t]
    if not texts:
        return "not_evaluable"
    if claim.kind == "model_code":
        return "supported" if any(claim.key in t for t in texts) else "unsupported"
    vals = [v for t in texts for v in _values_in(t)]
    if any(u == claim.unit and n == claim.number for _, u, n in vals):
        return "supported"
    if any(
        left == claim.left and u == claim.unit and n != claim.number
        for left, u, n in vals
        if left and claim.left
    ):
        return "conflicting"
    return "unsupported"


def apply_judge(
    claim: Claim, texts: list[str], label: str, judge: Callable[[Claim, list[str]], str] | None
) -> tuple[str, str]:
    """(라벨, 방법). 판정기는 결정론이 unsupported/conflicting 으로 본 주장에만 쓴다. 잘못된 출력은 not_evaluable(0점·확정 아님)."""
    if judge is None or label not in ("unsupported", "conflicting"):
        return label, "deterministic"
    out = judge(claim, texts)
    if out not in JUDGE_OK:
        return "not_evaluable", "judge(unvalidated):invalid_output"
    return {"supported": "supported", "conflict": "conflicting", "unknown": "not_evaluable"}[
        out
    ], "judge(unvalidated)"


def analyze_record(
    item: Mapping[str, Any],
    rec: Mapping[str, Any],
    chunk_text: Callable[[str], str | None],
    *,
    judge: Callable[[Claim, list[str]], str] | None = None,
) -> dict[str, Any]:
    """한 문항의 추가 주장 점검. 답변(status=answered)만 본다. chunk_text(chunk_id) → 본문 또는 None."""
    base = {
        "qid": rec.get("qid"),
        "evaluated": False,
        "claims": [],
        "counts": dict.fromkeys(LABELS, 0),
        "unverifiable_sentences": 0,
    }
    if rec.get("status") != "answered":
        return base
    claims, unverifiable = extract_claims(rec.get("answer") or "")
    texts = [t for t in (chunk_text(c) for c in rec.get("citations", [])) if t]
    rows = []
    counts = dict.fromkeys(LABELS, 0)
    for c in claims:
        if required_covered(c, item.get("key_facts") or []):
            continue  # 필수 사실이 이미 다루는 값 — Answer 채점의 몫
        label = check_claim(c, texts)
        label, method = apply_judge(c, texts, label, judge)
        counts[label] += 1
        rows.append(
            {
                "claim": c.text,
                "kind": c.kind,
                "label": label,
                "method": method,
                "sentence": c.sentence[:120],
            }
        )
    return {
        **base,
        "evaluated": True,
        "claims": rows,
        "counts": counts,
        "unverifiable_sentences": unverifiable,
    }


def extra_facts_report(
    items: Mapping[str, Mapping[str, Any]],
    recs: Mapping[str, Mapping[str, Any]],
    chunk_text: Callable[[str], str | None],
    *,
    answer_scores: Mapping[str, float | None] | None = None,
    judge: Callable[[Claim, list[str]], str] | None = None,
) -> dict[str, Any]:
    """여러 문항 집계. required 는 기존 Answer 점수를 그대로 전달할 뿐 합산하지 않는다."""
    per = {}
    tot = dict.fromkeys(LABELS, 0)
    n_eval = n_with_extra = n_flagged = 0
    for q, rec in recs.items():
        it = items.get(q)
        if it is None:
            continue
        a = analyze_record(it, rec, chunk_text, judge=judge)
        per[q] = a
        if a["evaluated"]:
            n_eval += 1
            for k in LABELS:
                tot[k] += a["counts"][k]
            n_with_extra += sum(a["counts"].values()) > 0
            n_flagged += (a["counts"]["unsupported"] + a["counts"]["conflicting"]) > 0
    req = [v for v in (answer_scores or {}).values() if v is not None]
    return {
        "validated": False,
        "note": "검증되지 않은 진단 지표 — 확정적 환각 점수 아님. 사람 감사 표본과의 일치도 검증 전에는 후보로만 읽는다. Answer 점수를 바꾸지 않는다",
        "required_answer_mean": (sum(req) / len(req)) if req else None,
        "n_answers_evaluated": n_eval,
        "n_answers_with_extra_claims": n_with_extra,
        "n_answers_flagged": n_flagged,
        "claims": tot,
        "per_question": per,
    }
