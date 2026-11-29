"""E-04 거부 정책 실험의 문항별 행동 분류와 정책 암 비교. 결정론·API 호출 0(점수는 채점 캐시에서 온 값을 받는다).

분류(문항 × 응답 기록 → 한 칸):
- normal_answer 정상 답변 / partial_answer 부분 답변 / wrong_answer 필수 사실을 틀리거나 못 맞힌 답변
- unjust_refusal 정답형 부당 거부 / normal_refusal 근거 없음 정상 거부 / ungrounded_answer 근거 없음 문항에 답함(False Answer)
- system_failure 오류·타임아웃 / unscored 채점 실패(점수 None — 모델 오답이 아니다)
추가 표지(칸과 별개): not_found_phrase(답변에 '확인되지 않는다' 서술), partial_confirmed(확인된 서술 뒤에 못 찾음 — Keep Partial Answer 가 살리는 형태),
negative_claim(부정·미지원 서술), tri_state(결정론 추론의 TRUE/FALSE/UNKNOWN 상태, trace 가 있을 때).
- '근거가 있는 미지원 기능 판정': 정답형인데 key_facts 자체가 부정 서술(지원하지 않는다·없다)인 문항을 따로 센다 — 부정 판정을 맞혔는가(1) / 틀렸는가(0) /
  부당 거부로 놓쳤는가. 별도 사이드카 라벨(qid → answer_scope)이 있으면 기대 행동과 맞는지(policy_match)도 낸다. 라벨이 없으면 판정하지 않는다.

한계: 구조적 검증(`reasoning`)은 '존재'만 보증하며 의미 검증이 아니다(D-10). tri_state 는 그 상태를 그대로 전달할 뿐 의미 정답으로 해석하지 않는다.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from brag.generate.generator import _CONFIRMED_THEN_NOT_FOUND

from .eval_registry import wilson

CATEGORIES = (
    "normal_answer",
    "partial_answer",
    "wrong_answer",
    "unjust_refusal",
    "normal_refusal",
    "ungrounded_answer",
    "system_failure",
    "unscored",
)
FAILURE = {"retrieval_error", "generation_error", "timeout"}
NOT_FOUND = re.compile(r"확인되지|찾을 수 없|나와 있지|알 수 없|제공되지")
NEGATIVE = re.compile(
    r"지원하지|지원되지|없습니다|없다|불가능|할 수 없|사용할 수 없|않습니다|않는다"
)
SCOPES = {
    # answer_scope → 기대 행동
    "complete": "answer",
    "partial": "partial_answer",
    "none": "refuse",
    "false_premise": "correct_or_refuse",
    "nonexistent_spec": "refuse",
    "non_target": "refuse",
    "other_model": "answer_asked_model_or_refuse",
}


def key_fact_is_negative(item: Mapping[str, Any]) -> bool:
    """정답형 문항의 key_facts 가 부정·미지원 서술을 포함하는가(근거가 있는 미지원 판정 문항)."""
    return bool(item.get("answerable")) and any(
        NEGATIVE.search(f or "") for f in item.get("key_facts") or []
    )


def classify(
    item: Mapping[str, Any],
    rec: Mapping[str, Any],
    answer_score: float | None,
    *,
    scope: str | None = None,
    trace: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    status = rec.get("status")
    answer = rec.get("answer") or ""
    out: dict[str, Any] = {"qid": rec.get("qid"), "status": status, "answer_score": answer_score}
    refused = status == "insufficient_evidence"
    answered = status == "answered"
    if status in FAILURE:
        cat = "system_failure"
    elif not item["answerable"]:
        cat = "normal_refusal" if refused else "ungrounded_answer"
    elif refused:
        cat = "unjust_refusal"
    elif answer_score is None:
        cat = "unscored"
    elif answer_score >= 1.0:
        cat = "normal_answer"
    elif answer_score > 0.0:
        cat = "partial_answer"
    else:
        cat = "wrong_answer"
    out["category"] = cat
    out["not_found_phrase"] = bool(answered and NOT_FOUND.search(answer))
    out["partial_confirmed"] = bool(answered and _CONFIRMED_THEN_NOT_FOUND.search(answer))
    out["negative_claim"] = bool(answered and NEGATIVE.search(answer))
    states = ((trace or {}).get("reason") or {}).get("states") or {}
    # 상태 문자열은 "TRUE:stated"·"UNKNOWN:dash" 처럼 사유가 붙는다 → 상태(앞부분)만 센다
    out["tri_state"] = (
        dict(Counter(str(v).split(":")[0] for v in states.values())) if states else None
    )
    if key_fact_is_negative(item):
        out["supported_negation"] = (
            "missed_by_refusal"
            if cat == "unjust_refusal"
            else (
                "correct"
                if cat == "normal_answer"
                else ("wrong" if cat in ("wrong_answer", "partial_answer") else "n/a")
            )
        )
    if scope is not None:
        expect = SCOPES.get(scope)
        out["scope"], out["expected"] = scope, expect
        out["policy_match"] = _match(expect, cat)
    return out


def _match(expect: str | None, cat: str) -> bool | None:
    if expect is None:
        return None
    if expect == "answer":
        return cat == "normal_answer"
    if expect == "partial_answer":
        return cat in ("partial_answer", "normal_answer")
    if expect == "refuse":
        return cat == "normal_refusal"
    if expect in ("correct_or_refuse", "answer_asked_model_or_refuse"):
        return cat in ("normal_answer", "normal_refusal")
    return None


def taxonomy_table(
    items: Mapping[str, Mapping[str, Any]],
    recs: Mapping[str, Mapping[str, Any]],
    scores: Mapping[str, float | None],
    *,
    sidecar: Mapping[str, str] | None = None,
    traces: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """문항별 분류 + 칸별 건수 + 비율(Wilson 95% 구간). 기대 문항 중 기록이 없으면 'missing' 으로 따로 센다(분모에서 빼지 않는다)."""
    rows: dict[str, dict[str, Any]] = {}
    missing = []
    for q, it in items.items():
        r = recs.get(q)
        if r is None:
            missing.append(q)
            continue
        rows[q] = classify(
            it, r, scores.get(q), scope=(sidecar or {}).get(q), trace=(traces or {}).get(q)
        )
    counts = Counter(v["category"] for v in rows.values())
    n_ans = sum(1 for q in rows if items[q]["answerable"])
    n_no = sum(1 for q in rows if not items[q]["answerable"])

    def rate(k: int, n: int) -> dict[str, Any]:
        lo, hi = wilson(k, n)
        return {
            "k": k,
            "n": n,
            "rate": (k / n) if n else None,
            "wilson95": [round(lo, 3), round(hi, 3)],
        }

    neg = [v["supported_negation"] for v in rows.values() if "supported_negation" in v]
    tri = Counter()
    for v in rows.values():
        for s, c in (v["tri_state"] or {}).items():
            tri[s] += c
    return {
        "n": len(rows),
        "missing": missing,
        "counts": {c: counts.get(c, 0) for c in CATEGORIES},
        "rates": {
            "unjust_refusal_rate": rate(counts.get("unjust_refusal", 0), n_ans),
            "false_answer_rate": rate(counts.get("ungrounded_answer", 0), n_no),
            "normal_refusal_rate": rate(counts.get("normal_refusal", 0), n_no),
            "partial_answer_rate": rate(counts.get("partial_answer", 0), n_ans),
        },
        "markers": {
            "not_found_phrase": sum(v["not_found_phrase"] for v in rows.values()),
            "partial_confirmed": sum(v["partial_confirmed"] for v in rows.values()),
            "negative_claim": sum(v["negative_claim"] for v in rows.values()),
        },
        "supported_negation": dict(Counter(neg)),
        "tri_state": dict(tri) or None,
        "policy_match": rate(
            sum(v.get("policy_match") is True for v in rows.values()),
            sum(v.get("policy_match") is not None for v in rows.values()),
        ),
        "interpretation_limit": (
            "소표본(수십 문항) — 5%↔15% 차이는 판별하지 못한다. Wilson 구간 비중첩은 보수적인 참고 기준일 뿐 통계적 유의성 검정이 아니다. "
            "같은 문항을 정책별로 반복 평가하므로 반복 회차는 독립 문항이 아니다 — 정책 비교는 문항 단위 대응표와 paired_stats"
            "(문항 단위 paired bootstrap·부호 검정, 참고용)로 본다. 구조적 상태는 의미 정답이 아니다"
        ),
        "rows": rows,
    }


def policy_compare(base: Mapping[str, Any], arm: Mapping[str, Any]) -> dict[str, Any]:
    """같은 문항의 기준 arm → 비교 arm 칸 이동(어느 문항이 좋아지고 나빠졌는지). 합계만 보고 상쇄를 놓치지 않는다."""
    flips: Counter = Counter()
    moved: dict[str, tuple[str, str]] = {}
    for q, b in base["rows"].items():
        a = arm["rows"].get(q)
        if a is None or a["category"] == b["category"]:
            continue
        flips[f"{b['category']}→{a['category']}"] += 1
        moved[q] = (b["category"], a["category"])
    good = {
        ("unjust_refusal", "normal_answer"),
        ("unjust_refusal", "partial_answer"),
        ("wrong_answer", "normal_answer"),
        ("wrong_answer", "partial_answer"),
        ("partial_answer", "normal_answer"),
        ("ungrounded_answer", "normal_refusal"),
    }
    bad = {(b, a) for a, b in good} | {("normal_refusal", "ungrounded_answer")}
    return {
        "flips": dict(flips),
        "improved": sorted(q for q, m in moved.items() if m in good),
        "regressed": sorted(q for q, m in moved.items() if m in bad),
        "false_answer_delta": arm["counts"]["ungrounded_answer"]
        - base["counts"]["ungrounded_answer"],
        "unjust_refusal_delta": arm["counts"]["unjust_refusal"] - base["counts"]["unjust_refusal"],
    }
