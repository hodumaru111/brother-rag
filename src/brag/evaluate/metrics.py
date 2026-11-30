"""발제문 6단계 지표를 그대로 구현한다. 분모 규칙을 바꾸지 말 것.

- 응답이 없는 문항(기록 누락)·오류·타임아웃은 0점, 성공으로 세지 않음
- 정답형에 대한 거부(insufficient_evidence)는 오답
- Hit@k 는 정답형 전체가 분모, 정답 근거는 '문서+페이지'로 판정
"""

from __future__ import annotations

import math
from typing import Any

from brag.schemas import (
    COMPLETED,
    FINAL_STAGE_ORDER,
    EvalItem,
    Grade,
    RetrievalHit,
    RunRecord,
    Stage,
    Status,
)


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    pos = (len(s) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return round(s[lo] + (s[hi] - s[lo]) * (pos - lo), 1)


def final_hits(rec: RunRecord) -> list[RetrievalHit]:
    for st in FINAL_STAGE_ORDER:
        if st in rec.retrieval:
            return rec.retrieval[st]
    return []


def is_hit(hits: list[RetrievalHit], item: EvalItem, k: int) -> bool:
    for h in sorted(hits, key=lambda x: x.rank)[:k]:
        for g in item.gold_evidence:
            if h.document_id == g.document_id and h.page_start <= g.page <= h.page_end:
                return True
    return False


def is_hit_all(hits: list[RetrievalHit], item: EvalItem, k: int) -> bool:
    """모든 gold 근거(문서+쪽)가 상위 k 안에 있는가(hit_all@k). is_hit(any-gold, OR) 의 의미는 바꾸지 않는다.

    Gold 스키마(GoldEvidence)에는 '대체 가능 근거'를 표시하는 필드가 없고, Evidence 점수도 gold 쪽 전부를 AND 로 센다.
    따라서 gold_evidence 의 모든 항목을 필수로 본다. gold 가 없으면(근거 없음) 판정하지 않는다(False).
    """
    if not item.gold_evidence:
        return False
    top = sorted(hits, key=lambda x: x.rank)[:k]
    return all(
        any(h.document_id == g.document_id and h.page_start <= g.page <= h.page_end for h in top)
        for g in item.gold_evidence
    )


EVIDENCE_DENOMINATORS = ("answered_graded", "answerable_all")


def _ratio(num: float, den: int) -> float | None:
    return round(num / den, 4) if den else None


def compute_metrics(
    items: list[EvalItem],
    records: list[RunRecord],
    grades: list[Grade] | None = None,
    k: int = 5,
    timeout_ms: float = 60_000,
    evidence_denominator: str = "answered_graded",
) -> dict[str, Any]:
    """evidence_denominator — Evidence 분모 정책(결과 evidence_policy 에 기록, 두 값은 항상 evidence_by_policy 에도 있다):
    - "answered_graded"(기본, 기존 동작 유지): 정답형 중 실제로 답했고 채점된 문항만 분모(거부·오류·누락 제외).
    - "answerable_all": 정답형 전체가 분모, 거부·오류·누락은 0 (대회 기록에 대응하는 내부 정책. 공식 채점기와 같다고 주장하지 않는다).
      답했는데 채점이 없는 정답형이 있으면 값은 None(미완료).
    """
    if evidence_denominator not in EVIDENCE_DENOMINATORS:
        raise ValueError(f"evidence_denominator 는 {EVIDENCE_DENOMINATORS} 중 하나")
    rec_by = {r.qid: r for r in records}
    grade_by = {g.qid: g for g in (grades or [])}
    n = len(items)
    answerable = [it for it in items if it.answerable]
    no_ev = [it for it in items if not it.answerable]

    def status(it: EvalItem) -> Status | None:
        r = rec_by.get(it.qid)
        return r.status if r else None

    # ── Answer Accuracy ──
    ans_scores: list[float] = []
    ungraded: list[str] = []
    for it in items:
        st = status(it)
        if st not in COMPLETED:
            ans_scores.append(0.0)  # 오류·타임아웃·누락
        elif not it.answerable:
            ans_scores.append(1.0 if st == Status.INSUFFICIENT_EVIDENCE else 0.0)
        elif st == Status.INSUFFICIENT_EVIDENCE:
            ans_scores.append(0.0)  # 부당 거부
        elif it.qid in grade_by:
            ans_scores.append(grade_by[it.qid].answer_score)
        else:
            ungraded.append(it.qid)

    # ── Evidence Accuracy (정답형 중 실제로 답한 문항) ──
    ev_scores = [
        grade_by[it.qid].evidence_score or 0.0
        for it in answerable
        if status(it) == Status.ANSWERED and it.qid in grade_by
    ]

    ev_unscored = [
        it.qid for it in answerable if status(it) == Status.ANSWERED and it.qid not in grade_by
    ]
    ev_all = [
        (grade_by[it.qid].evidence_score or 0.0)
        if status(it) == Status.ANSWERED and it.qid in grade_by
        else 0.0
        for it in answerable
    ]
    ev_all_acc = None if ev_unscored else _ratio(sum(ev_all), len(answerable))
    ev_answered_acc = _ratio(sum(ev_scores), len(ev_scores))

    # ── Hit@k (정답형 전체 분모) + 단계별 ──
    hits = sum(
        1 for it in answerable if it.qid in rec_by and is_hit(final_hits(rec_by[it.qid]), it, k)
    )
    hits_all = sum(
        1 for it in answerable if it.qid in rec_by and is_hit_all(final_hits(rec_by[it.qid]), it, k)
    )
    hit_by_stage: dict[str, float | None] = {}
    for st in Stage:
        if any(it.qid in rec_by and st in rec_by[it.qid].retrieval for it in answerable):
            c = sum(
                1
                for it in answerable
                if it.qid in rec_by
                and st in rec_by[it.qid].retrieval
                and is_hit(rec_by[it.qid].retrieval[st], it, k)
            )
            hit_by_stage[str(st)] = _ratio(c, len(answerable))

    # ── Abstention ──
    answered_ok = sum(1 for it in answerable if status(it) == Status.ANSWERED)
    refused_ok = sum(1 for it in no_ev if status(it) == Status.INSUFFICIENT_EVIDENCE)
    false_refusal = sum(1 for it in answerable if status(it) == Status.INSUFFICIENT_EVIDENCE)
    unsupported = sum(1 for it in no_ev if status(it) == Status.ANSWERED)

    # ── Latency / 안정성 ──
    recs = [rec_by[it.qid] for it in items if it.qid in rec_by]
    done_lat = [r.latency_ms for r in recs if r.status in COMPLETED]
    n_timeout = sum(1 for r in recs if r.status == Status.TIMEOUT or r.latency_ms > timeout_ms)
    n_error = sum(1 for r in recs if r.status in {Status.RETRIEVAL_ERROR, Status.GENERATION_ERROR})

    # ── Tokens / Cost (재시도 포함 모든 호출, 분모 = 전체 시도 문항) ──
    calls = [c for r in recs for c in r.llm_calls]
    tin = sum(c.input_tokens for c in calls)
    tout = sum(c.output_tokens for c in calls)
    cost = sum(c.cost_usd for c in calls)

    out: dict[str, Any] = {
        "n_items": n,
        "n_answerable": len(answerable),
        "n_no_evidence": len(no_ev),
        # 채점이 다 끝나야 공식값. 미채점이 있으면 None, partial은 참고용
        "answer_accuracy": _ratio(sum(ans_scores), len(ans_scores)) if not ungraded else None,
        "answer_accuracy_partial": _ratio(sum(ans_scores), len(ans_scores)),
        "n_ungraded": len(ungraded),
        "ungraded_qids": ungraded,
        "evidence_accuracy": ev_answered_acc
        if evidence_denominator == "answered_graded"
        else ev_all_acc,
        "n_evidence_graded": len(ev_scores),
        "evidence_policy": evidence_denominator,
        "evidence_denominator_n": len(ev_scores)
        if evidence_denominator == "answered_graded"
        else len(answerable),
        "evidence_by_policy": {
            "answered_graded": ev_answered_acc,
            "answerable_all": ev_all_acc,
        },
        # hit@k = gold 중 하나라도(OR). hit_all@k = gold 전부(AND, 다중 필수 근거 진단). Gold 에 대체 근거 표기가 없어 전부 필수로 본다
        f"hit@{k}": _ratio(hits, len(answerable)),
        f"hit_all@{k}": _ratio(hits_all, len(answerable)),
        "n_multi_gold": sum(1 for it in answerable if len(it.gold_evidence) > 1),
        f"hit@{k}_by_stage": hit_by_stage,
        "abstention_accuracy": _ratio(answered_ok + refused_ok, n),
        "no_evidence_refusal_rate": _ratio(refused_ok, len(no_ev)),
        "false_refusal_rate": _ratio(false_refusal, len(answerable)),
        "unsupported_answer_rate": _ratio(unsupported, len(no_ev)),
        "latency_ms": {
            "n_completed": len(done_lat),
            "mean": round(sum(done_lat) / len(done_lat), 1) if done_lat else None,
            "p50": percentile(done_lat, 50),
            "p95": percentile(done_lat, 95),
        },
        "n_error": n_error,
        "n_timeout": n_timeout,
        "n_missing": n - len(recs),
        "success_rate": _ratio(sum(1 for r in recs if r.status in COMPLETED), n),
        "timeout_rate": _ratio(n_timeout, n),
        "tokens": {
            "input": tin,
            "output": tout,
            "total": tin + tout,
            "avg_per_question": round((tin + tout) / n, 1) if n else None,
            "n_calls": len(calls),
            "n_retries": sum(1 for c in calls if c.attempt > 0),
            "n_estimated_calls": sum(1 for c in calls if c.token_source == "estimated"),
        },
        "cost_usd": {"total": round(cost, 6), "per_question": round(cost / n, 6) if n else None},
    }

    cached = [r for r in recs if r.cache_hit is not None]
    if cached:

        def _grp(flag: bool) -> dict[str, Any]:
            g = [r for r in cached if r.cache_hit is flag]
            lat = [r.latency_ms for r in g]
            return {
                "n": len(g),
                "latency_mean": round(sum(lat) / len(lat), 1) if lat else None,
                "latency_p50": percentile(lat, 50),
                "tokens_total": sum(
                    c.input_tokens + c.output_tokens for r in g for c in r.llm_calls
                ),
                "cost_usd": round(sum(c.cost_usd for r in g for c in r.llm_calls), 6),
            }

        out["cache"] = {"hit": _grp(True), "miss": _grp(False)}
    return out
