"""실제 A/B 실험 기록(오프라인) 진단 Adapter — 기존 Cause·DiagnosticStatus·Stage 어휘를 재사용한다. API·LLM·네트워크 없음.

입력(모두 읽기 전용, 파일 SHA-256 을 출처로 기록):
- `real-trace-facts-1` 사이드카(scripts/real_trace_facts.py 가 AF 도구로 단계별 필수 사실 존재 여부 계산; 본문 없음),
- B 트레이스 패키지 ZIP(01/04 문항별 기록·03·06·08 등),
- A DEV40 `llmops_metrics.v1` JSONL(+ graded.json: A 잠정 채점).
계약:
- A 기록과 B 기록은 채점기·실행이 달라 **점수를 섞지 않는다**(비교 가드가 평가셋·채점기·반복 횟수·코드가 다르면 직접 비교를 막거나 제한).
- 미측정은 0 이 아니라 None/UNMEASURED. 실제 공급자 토큰과 추정 토큰은 다른 필드. 캐시 미보고는 UNMEASURED.
- 공식 점수가 아니다: 공식 중앙값(M)·독립 2회 결과가 없으면 토큰 조정 점수는 계산하지 않는다(NOT_COMPUTABLE).
- 진단은 문항별 하드코딩 없이 '단계별 필수 사실 존재 여부' 규칙만 쓴다(Gold 는 채점용 사실 목록으로만 사용)."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from .diagnostic_contracts import Cause, DiagnosticStatus, Stage

FACTS_FORMAT = "real-trace-facts-1"
REGISTRATION_FORMAT = "lab-real-trace-registration-1"
MAX_BYTES = 64 * 1024 * 1024
STAGE_ORDER = ("pool", "pre_context", "final_context")
# llmops_audit(AF V2 미커밋) 의 본문 조회가 AF 단위와 C0 조각을 같은 ID 로 덮어써 AF 쪽 본문 기반 지표가 오염됨 → 교정 전까지 본문·태그·휴리스틱 지표는 사용하지 않는다
SUPERSEDED = "SUPERSEDED(llmops_audit ID 충돌 결함, 구성 계열별 본문 조회로 교정 필요)"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def read_source(path, *, expected_sha256=None):
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise ValueError("real_trace_source_not_file")
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("real_trace_source_too_large")
    raw = p.read_bytes()
    sha = sha256_bytes(raw)
    if expected_sha256 is not None and sha != expected_sha256.lower():
        raise ValueError("real_trace_source_sha_mismatch")
    return raw, sha


# ───────────── 입력 로더 ─────────────
def load_facts(path, *, expected_sha256=None):
    raw, sha = read_source(path, expected_sha256=expected_sha256)
    doc = json.loads(raw.decode("utf-8-sig"))
    if doc.get("format") != FACTS_FORMAT:
        raise ValueError("facts_format")
    seen = set()
    for r in doc["records"]:
        key = (r["source"], r["arm"], r["qid"])
        if key in seen:
            raise ValueError("duplicate_real_trace_record")
        seen.add(key)
        for st in STAGE_ORDER:
            b = r["stages"][st]
            if b["facts_present"] is not None and (
                b["facts_missing"] is None
                or b["facts_present"] + len(b["facts_missing"]) != r["gold"]["facts_total"]
            ):
                raise ValueError("facts_sidecar_inconsistent")
    return doc, sha


def _jsonl(raw):
    return [json.loads(x) for x in raw.decode("utf-8-sig").splitlines() if x.strip()]


def load_b_package(path, *, expected_sha256=None):
    """B 패키지에서 문항별 결과(01/04)·QSG(06)·후보 지표(08)를 읽는다(원본 ZIP 불변, 메모리에서만)."""
    raw, sha = read_source(path, expected_sha256=expected_sha256)
    out = {"sha256": sha, "bytes": len(raw), "outcomes": {}, "qsg": [], "commits": {}, "files": []}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        out["files"] = sorted(n for n in z.namelist() if not n.endswith("/"))
        for name, arm in (
            ("01_R3-ADAPT-RR_per_question.jsonl", "R3-ADAPT-RR"),
            ("04_AF-U1-LITE-SEL_per_question.jsonl", "AF-U1-LITE-SEL"),
        ):
            for r in _jsonl(z.read(name)):
                out["outcomes"][(arm, r["qid"])] = {
                    "answer_score": r.get("answer_score"),
                    "evidence_score": r.get("evidence_score"),
                    "status": r.get("status"),
                    "false_refusal": bool(r.get("false_refusal")),
                    "tokens_in": r.get("tokens_in"),
                    "tokens_out": r.get("tokens_out"),
                    "llm_calls": r.get("llm_calls"),
                    "latency_s": r.get("latency_s"),
                    "selected_k": (r.get("trace") or {}).get("selected_k"),
                    "cited_pages": r.get("cited_pages"),
                }
        out["qsg"] = _jsonl(z.read("06_QSG_improved_vs_k5mx.jsonl"))
        md = z.read("08_candidate_metrics_DEV40.md").decode("utf-8")
    for line in md.splitlines():
        cols = [c.strip() for c in line.strip("|").split("|")]
        if len(cols) > 3 and cols[0].startswith("#"):
            out["commits"][cols[1]] = cols[2]
    return out


def load_a_graded(path):
    raw, sha = read_source(path)
    rows = json.loads(raw.decode("utf-8-sig"))
    return {(r["arm"], r["qid"]): r for r in rows}, sha


def load_llmops(path):
    raw, sha = read_source(path)
    rows = _jsonl(raw)
    for r in rows:
        if r.get("schema") != "llmops_metrics.v1":
            raise ValueError("llmops_schema")
    return {(r["arm"], r["qid"]): r for r in rows}, sha


# ───────────── 진단 ─────────────
def _missing(rec, stage):
    b = rec["stages"][stage]
    return None if b["facts_missing"] is None else set(b["facts_missing"])


def diagnose(rec, outcome):
    """단계별 필수 사실 존재 여부로 원인을 분류한다. outcome: {failed: bool|None, refused: bool|None}."""
    failed, refused = outcome.get("failed"), outcome.get("refused")
    total = rec["gold"]["facts_total"]
    res = {
        "source": rec["source"], "arm": rec["arm"], "qid": rec["qid"], "causes": [], "flags": [],
        "per_fact": [], "status": DiagnosticStatus.INSUFFICIENT_EVIDENCE.value, "stage": None,
        "outcome_failed": failed,
    }  # fmt: skip
    mp, mpre, mf = (_missing(rec, s) for s in STAGE_ORDER)
    unres = sum(rec["stages"][s]["unresolved"] for s in STAGE_ORDER)
    final = rec["stages"]["final_context"]
    if not total and not rec["gold"]["pages"]:
        # 근거 없음(답변 불가) 문항: 사실 단계 분석 대상이 아님 — 정상 거부 여부만
        res["status"] = DiagnosticStatus.NOT_APPLICABLE.value
        res["causes"] = [
            Cause.CORRECT_REFUSAL.value
            if failed is False
            else Cause.UNANSWERABLE_ANSWER.value
            if failed
            else Cause.REFUSAL_UNDETERMINED.value
        ]
        return res
    if total is None or mf is None or mp is None or mpre is None:
        res["causes"] = [Cause.CAUSE_UNRESOLVED.value]
        res["note"] = "필수 사실 목록 또는 근거 본문 연결 불가(UNMEASURED)"
        return res
    # 페이지 수준과 사실 수준 불일치(정답 쪽은 있는데 필수 사실이 없음)
    if final["page_hit"] and mf:
        res["flags"].append("PAGE_HIT_FACT_LOSS")
    if not rec["stages"]["pool"]["page_hit"] and len(mp) < total:
        res["flags"].append("FACT_PRESENT_WITHOUT_GOLD_PAGE")
    for i in sorted(mf):
        if i in mp:
            cause, stage = Cause.RETRIEVAL_MISS, Stage.RETRIEVAL
        elif i in mpre:
            cause, stage = Cause.RANKING_LOSS, Stage.RERANK
        else:
            cause, stage = Cause.CONTEXT_LOSS, Stage.CONTEXT
        res["per_fact"].append({"fact_index": i, "lost_at": stage.value, "cause": cause.value})
    lost = {p["cause"] for p in res["per_fact"]}
    if failed is False:
        # 답변은 맞았다: 손실이 있어도 '잠재 손실'일 뿐 오답 원인이 아니다
        res["causes"] = [Cause.CORRECT.value]
        res["status"] = DiagnosticStatus.NOT_APPLICABLE.value
        if lost:
            res["flags"].append("LATENT_FACT_LOSS_ANSWER_CORRECT")
        return res
    if lost:
        res["causes"] = sorted(lost)
        ordered = [Cause.CONTEXT_LOSS.value, Cause.RANKING_LOSS.value, Cause.RETRIEVAL_MISS.value]
        first = next(c for c in ordered if c in lost)
        res["stage"] = {
            Cause.CONTEXT_LOSS.value: "context",
            Cause.RANKING_LOSS.value: "rerank",
            Cause.RETRIEVAL_MISS.value: "retrieval",
        }[first]
        # 단계 사이 전이를 모두 관측한 CONTEXT_LOSS·RANKING_LOSS 는 확정, 검색 후보 밖(상위 20·후보 한계)은 의심
        confirmed = lost <= {Cause.CONTEXT_LOSS.value, Cause.RANKING_LOSS.value} and not unres
        res["status"] = (
            DiagnosticStatus.CONFIRMED if confirmed else DiagnosticStatus.SUSPECTED
        ).value
        if unres:
            res["flags"].append("BODY_UNRESOLVED")
        return res
    if failed:
        # 최종 근거에 모든 필수 사실이 있었는데 틀렸다 → 생성 단계 후보(채점 세부 없이는 의심 수준)
        res["causes"] = [(Cause.FALSE_REFUSAL if refused else Cause.FACT_OMISSION).value]
        res["stage"] = "generation"
        res["status"] = DiagnosticStatus.SUSPECTED.value
        res["flags"].append("GENERATION_OR_RUN_VARIANCE_CANDIDATE")
        return res
    res["causes"] = [Cause.CAUSE_UNRESOLVED.value]
    res["note"] = "결과(정오) 미확인"
    return res


def outcome_b(o):
    failed = bool(o["false_refusal"]) or (o["answer_score"] is not None and o["answer_score"] < 1.0)
    return {"failed": failed, "refused": o["status"] == "insufficient_evidence"}


def outcome_a(g):
    if g is None or g.get("score") is None:
        return {"failed": None, "refused": None}
    return {"failed": g["score"] < 1.0, "refused": g.get("status") == "insufficient_evidence"}


# ───────────── 비교 가드 ─────────────
IDENT = ("profile_digest", "scorer", "repeat_count", "code_ref", "config_id")


def comparability(left: dict, right: dict) -> dict:
    """같은 평가셋·채점기여야 점수 비교 가능. 코드·구성이 다르면 제한(원인 귀속 금지)."""
    diff = [k for k in IDENT if left.get(k) != right.get(k)]
    if any(left.get(k) is None or right.get(k) is None for k in ("profile_digest", "scorer")):
        return {"verdict": "BLOCKED", "reasons": ["profile_or_scorer_unknown"], "differs": diff}
    if "profile_digest" in diff or "scorer" in diff:
        return {
            "verdict": "BLOCKED",
            "reasons": [f"different_{k}" for k in ("profile_digest", "scorer") if k in diff],
            "differs": diff,
        }
    if "repeat_count" in diff:
        return {"verdict": "BLOCKED", "reasons": ["different_repeat_count"], "differs": diff}
    if diff:
        return {"verdict": "LIMITED", "reasons": [f"different_{k}" for k in diff], "differs": diff}
    single = left.get("repeat_count", 1) < 2
    return {
        "verdict": "DIRECT_SINGLE_RUN" if single else "DIRECT",
        "reasons": ["single_run_no_min_of_2"] if single else [],
        "differs": [],
    }


# ───────────── 공식 토큰 정책(내부 실험 적용) ─────────────
def official_token_adjustment(t1, t2, median, base_score, *, answer_cache_hit_round2=False):
    """T = 1·2회차 실제 보고 토큰 합계, M = 일반 팀 대표 제출 중앙값. 공식 값이 없으면 NOT_COMPUTABLE.
    완성 답변 캐시로 2회차를 재사용했다면 2회차 토큰을 1회차 값으로 대체한다(독립 재현으로 인정하지 않음)."""
    if t1 is None or t2 is None or median is None or median <= 0 or base_score is None:
        return {"status": "NOT_COMPUTABLE", "adjustment": None}
    t = t1 + (t1 if answer_cache_hit_round2 else t2)
    r = t / median
    if r <= 1:
        adj = 5 * (1 - r) if base_score >= 70 else 0.0
    else:
        adj = max(-10.0, -15 * math.log2(r))
    return {
        "status": "COMPUTED",
        "adjustment": round(adj, 4),
        "T": t,
        "M": median,
        "ratio": round(r, 4),
    }


def cache_field(value):
    """공급자 캐시 입력 토큰: 미보고(None)는 0 이 아니라 UNMEASURED."""
    return "UNMEASURED" if value is None else value


# ───────────── QSG·슬롯 도착 위험 ─────────────
def slot_arrival_candidates(qsg_rows, k_final=8):
    """정답 페이지가 최종 근거의 마지막 자리(문서 보장 슬롯 후보)에만 있는 질문 → 슬롯 제거 규칙(F14 등)의 회귀 위험 후보.
    (확정 회귀가 아님: 실제 적용 결과가 없음)"""

    def page(c):
        d, p, _ = c.rsplit(":", 2)
        return d, int(p[1:])

    by_q = defaultdict(list)
    for r in qsg_rows:
        gold = {(g.split(":")[0], int(g.split(":p")[1])) for g in r["gold_pages"]}
        ranks = [n for n, c in enumerate(r[r["arm"]]["retrieved_top10"], 1) if page(c) in gold]
        cited = any(page(c) in gold for c in r[r["arm"]]["citations"])
        by_q[r["qid"]].append(
            {"arm": r["arm"], "positions": ranks, "cited": cited, "score": r["answer_score"]}
        )
    out = []
    for q, arms in sorted(by_q.items()):
        only_last = [a for a in arms if a["positions"] == [k_final]]
        also = [a for a in arms if k_final in a["positions"] and a["positions"] != [k_final]]
        if only_last:
            out.append({"qid": q, "risk": "REGRESSION_RISK_CANDIDATE", "arms_only_last_slot": [a["arm"] for a in only_last],
                        "arms_also_earlier": [a["arm"] for a in also], "cited": all(a["cited"] for a in only_last)})  # fmt: skip
        elif also:
            out.append({"qid": q, "risk": "PARTIAL_ALSO_EARLIER_POSITION", "arms_only_last_slot": [], "arms_also_earlier": [a["arm"] for a in also], "cited": all(a["cited"] for a in also)})  # fmt: skip
    return out


# ───────────── 유료 평가 계획 정합성 ─────────────
def plan_review(
    *,
    per_record,
    arms_recommended,
    arms_in_plan_mode,
    questions,
    rounds,
    extra_questions=0,
    grading_api_calls=None,
):
    """per_record: llmops 실측에서 구한 기록당 호출·비용. 채점 API 호출은 확인 전까지 0 으로 계산하지 않는다."""
    n_rec = len(arms_recommended) * (questions + extra_questions) * rounds
    calls = {k: round(v * n_rec) for k, v in per_record["calls"].items()}
    usd = round(per_record["usd"] * n_rec, 4)
    warn = []
    if set(arms_recommended) != set(arms_in_plan_mode):
        warn.append(
            {
                "code": "PLAN_MODE_ARMS_MISMATCH",
                "recommended": sorted(arms_recommended),
                "plan_mode": sorted(arms_in_plan_mode),
            }
        )
    if grading_api_calls is None:
        warn.append(
            {
                "code": "GRADING_COST_UNCONFIRMED",
                "note": "B Evidence 채점기의 LLM 호출 여부·비용 미확인 — 0 으로 계산하지 않음",
            }
        )
    return {
        "records": n_rec,
        "calls": calls,
        "calls_total": sum(calls.values()),
        "usd_estimate_provider_usage_only": usd,
        "total_cost": "UNCONFIRMED" if grading_api_calls is None else usd,
        "warnings": warn,
        "dispersion": "기록당 호출 수는 질문 분해 수에 따라 달라짐(임베딩 호출 분포는 calls_distribution)",
    }  # fmt: skip


# ───────────── 분석 ─────────────
def top10_mean(xs):
    xs = sorted(xs)
    t = xs[int(0.9 * len(xs)) :] or xs[-1:]
    return sum(t) / len(t) if t else None


def analyze(facts, b_pkg, a_graded, llmops, *, source_shas):
    records = facts["records"]
    diagnoses, per_arm = [], defaultdict(Counter)
    for rec in records:
        key = (rec["arm"], rec["qid"])
        if rec["source"] == "B_PKG":
            o = b_pkg["outcomes"].get(key)
            out = outcome_b(o) if o else {"failed": None, "refused": None}
        else:
            out = outcome_a(a_graded.get(key))
        d = diagnose(rec, out)
        d["gold_page_positions_final"] = rec.get("gold_page_positions_final")
        d["selected_k"] = rec.get("selected_k")
        diagnoses.append(d)
        arm_key = f"{rec['source']}:{rec['arm']}"
        per_arm[arm_key]["n"] += 1
        per_arm[arm_key]["failed"] += bool(d["outcome_failed"])
        for c in d["causes"]:
            per_arm[arm_key][c] += 1
        for f in d["flags"]:
            per_arm[arm_key][f] += 1
    # 오프라인 단계 지표(정답형, 사실 수준 vs 페이지 수준)
    stage_metrics = {}
    for arm_key in per_arm:
        src, arm = arm_key.split(":", 1)
        rs = [
            r
            for r in records
            if r["source"] == src and r["arm"] == arm and r["gold"]["facts_total"] is not None
        ]
        tot = sum(r["gold"]["facts_total"] for r in rs)
        stage_metrics[arm_key] = {
            "answerable_n": len(rs),
            "facts_total": tot,
            **{
                f"{st}_facts_present": sum(r["stages"][st]["facts_present"] or 0 for r in rs)
                for st in STAGE_ORDER
            },
            **{
                f"{st}_page_hit": sum(bool(r["stages"][st]["page_hit"]) for r in rs)
                for st in STAGE_ORDER
            },
            "full_facts_final": sum(
                1
                for r in rs
                if r["stages"]["final_context"]["facts_present"] == r["gold"]["facts_total"]
            ),
            "final_chars_mean": round(
                sum(r["stages"]["final_context"]["chars"] or 0 for r in rs) / max(len(rs), 1)
            ),
            "pre_chars_mean": round(
                sum(r["stages"]["pre_context"]["chars"] or 0 for r in rs) / max(len(rs), 1)
            ),
        }
    # LLMOps(실측) — A 는 llmops_metrics.v1, B 는 패키지의 공급자 토큰
    llm = {}
    by_arm = defaultdict(list)
    for (arm, _q), r in llmops.items():
        by_arm[arm].append(r)
    for arm, rs in by_arm.items():
        toks = [r["measured"]["in_tokens"] + r["measured"]["out_tokens"] for r in rs]
        purp = Counter()
        for r in rs:
            for p, c in r["measured"]["llm_calls_by_purpose"].items():
                purp[p] += c.get("calls", 0)
        llm["A_DEV40:" + arm] = {
            "n": len(rs), "evidence_class": "measured(provider usage)",
            "tokens_per_q_mean": round(sum(toks) / len(rs), 1), "tokens_top10pct_mean": round(top10_mean(toks), 1),
            "calls_by_purpose": dict(purp), "dup_line_rate_mean(text)": SUPERSEDED, "offtarget_model_units(tagged)": SUPERSEDED,
            "no_question_term_units(heuristic, review candidates)": SUPERSEDED,
            "cached_input_tokens": cache_field(None),
        }  # fmt: skip
    for arm in ("R3-ADAPT-RR", "AF-U1-LITE-SEL"):
        os_ = [o for (a, _q), o in b_pkg["outcomes"].items() if a == arm]
        toks = [o["tokens_in"] + o["tokens_out"] for o in os_]
        llm["B_PKG:" + arm] = {
            "n": len(os_), "evidence_class": "measured(B 보고 provider usage, 파일 단위 검증 불가)",
            "tokens_per_q_mean": round(sum(toks) / len(toks), 1), "tokens_top10pct_mean": round(top10_mean(toks), 1),
            "llm_calls_mean": round(sum(o["llm_calls"] for o in os_) / len(os_), 2),
            "latency_s_mean": round(sum(o["latency_s"] for o in os_) / len(os_), 2),
            "cached_input_tokens": cache_field(None),
        }  # fmt: skip
    # 실행 간 변동(같은 구성·같은 문항): 점수는 채점기가 달라 비교 금지, 상태(거부/답변)·정답 쪽 존재만 관측
    variance = []
    idx = {(r["source"], r["arm"], r["qid"]): r for r in records}
    arms_both = {a for a in {r["arm"] for r in records if r["source"] == "A_DEV40"}} & {
        r["arm"] for r in records if r["source"] == "B_PKG"
    }
    for arm in sorted(arms_both):
        for rec in records:
            if rec["source"] != "B_PKG" or rec["arm"] != arm:
                continue
            ra = idx.get(("A_DEV40", arm, rec["qid"]))
            ga, ob = a_graded.get((arm, rec["qid"])), b_pkg["outcomes"].get((arm, rec["qid"]))
            if not (ra and ga and ob):
                continue
            sa, sb = ga.get("status"), ob["status"]
            pa, pb = (
                ra["stages"]["final_context"]["page_hit"],
                rec["stages"]["final_context"]["page_hit"],
            )
            if sa != sb or pa != pb:
                variance.append({"arm": arm, "qid": rec["qid"], "status_A_vs_B": [sa, sb], "final_gold_page_A_vs_B": [pa, pb],
                                 "score_comparison": "BLOCKED(different scorer)", "cause": "UNVERIFIED(재작성 질의 trace 없음)"})  # fmt: skip
    pairs = []
    ident_pair = (
        {"profile_digest": facts["generator"].get("items_digest"), "scorer": "B_grader", "repeat_count": 1, "code_ref": b_pkg["commits"].get("R3-ADAPT-RR"), "config_id": "AF arms"},
        {"profile_digest": facts["generator"].get("items_digest"), "scorer": "B_grader", "repeat_count": 1, "code_ref": b_pkg["commits"].get("AF-U1-LITE-SEL"), "config_id": "AF arms"},
    )  # fmt: skip
    for (arm, q), o in sorted(b_pkg["outcomes"].items()):
        if arm != "R3-ADAPT-RR":
            continue
        base = b_pkg["outcomes"].get(("AF-U1-LITE-SEL", q))
        r1, r0 = idx.get(("B_PKG", "R3-ADAPT-RR", q)), idx.get(("B_PKG", "AF-U1-LITE-SEL", q))
        if not base or not r1 or not r0 or o["answer_score"] == base["answer_score"]:
            continue
        f1, f0 = (
            r1["stages"]["final_context"]["facts_present"],
            r0["stages"]["final_context"]["facts_present"],
        )
        pairs.append({
            "qid": q, "answer_score_R3_vs_U1": [o["answer_score"], base["answer_score"]], "final_facts_R3_vs_U1": [f1, f0],
            "pool_facts_R3_vs_U1": [r1["stages"]["pool"]["facts_present"], r0["stages"]["pool"]["facts_present"]],
            "classification": "SAME_FACT_COVERAGE_SCORE_DIFFERS(생성·실행 편차 후보)" if f1 == f0 and f1 is not None else "FACT_COVERAGE_DIFFERS(검색·Context 차이)" if f1 is not None else "UNMEASURED",
        })  # fmt: skip
    ident_a = {
        "profile_digest": facts["generator"].get("items_digest"),
        "scorer": "A_AI_provisional",
        "repeat_count": 1,
        "code_ref": "A_DEV40_runs(ca97231/d5ca3c5 계열)",
        "config_id": "AF arms",
    }
    ident_b = {"profile_digest": facts["generator"].get("items_digest"), "scorer": "B_grader", "repeat_count": 1, "code_ref": f"R3:{b_pkg['commits'].get('R3-ADAPT-RR')},U1:{b_pkg['commits'].get('AF-U1-LITE-SEL')}", "config_id": "AF arms"}  # fmt: skip
    return {
        "format": "lab-real-trace-report-1",
        "provenance": {
            "sources": source_shas,
            "sidecar_generator": facts["generator"],
            "implementation_state": "AF Ultimate V2 작업 트리 미커밋(staged) 상태에서 생성"
            if facts["generator"].get("af_uncommitted_changes")
            else "커밋된 AF 트리",
            "profile": facts["generator"].get("profile"),
            "items_digest": facts["generator"].get("items_digest"),
            "p185": "BLOCKED(원본 평가표 미확보)",
        },
        "comparability_A_vs_B": comparability(ident_a, ident_b),
        "records": len(records),
        "by_arm": {k: dict(v) for k, v in per_arm.items()},
        "stage_metrics": stage_metrics,
        "llmops": llm,
        "status_variance_across_runs": variance,
        "pairs_B_R3_vs_U1": {
            "comparability": comparability(*ident_pair),
            "differing_questions": pairs,
        },
        "method_notes": [
            "필수 사실 존재 판정은 본문 토큰 겹침(핵심 사실 토큰의 80% 이상) 프록시이며 의미 동치 판정이 아님 — 모든 단계에서 없는 사실은 프록시 한계일 수 있어 SUSPECTED",
            "후보 풀 = 검색 상위 20 ∪ 파이프라인 후보(모델 필터 뒤). 풀에 없으면 RETRIEVAL_MISS(풀 밖 순위는 미관측)",
            "CONTEXT_LOSS·RANKING_LOSS 는 단계 전이를 모두 관측해 CONFIRMED(본문 연결 실패가 없을 때)",
        ],
        "slot_arrival_risk(QSG)": slot_arrival_candidates(b_pkg["qsg"]),
        "diagnoses": diagnoses,
        "known_defects": [
            "AF V2 llmops_audit.text_lookup: AF 부모 단위(':0001')를 C0 조각 청크가 같은 ID 로 덮어씀 → 이전 보고의 'AF 핵심 사실 회수 0.60~0.70 < C 0.79~0.80' 은 측정 오류. 구성 계열별 본문 사전으로 재계산하면 최종 근거 사실 AF 70~73/82, C 65~66/82",
        ],
        "not_measured": [
            "FMT 질문 본문 없음 → FST 발동·형식 준수",
            "QSG 질문 본문 없음 → F14/F14Q 실제 적용 결과",
            "재작성 질의 trace 없음 → 변동 원인",
            "독립 2회·공식 중앙값 없음 → 재현성·토큰 조정 점수",
            "cached input tokens(공급자 미보고)",
            "호출별 정확도 기여도",
        ],  # fmt: skip
    }


def render_markdown(rep) -> str:
    L = ["# 실제 A/B 트레이스 진단 보고서 (내부 실험, 공식 점수 아님)", ""]
    p = rep["provenance"]
    L += [f"- 평가 프로필 {p['profile']} (items_digest `{p['items_digest']}`), P185: {p['p185']}", f"- 구현 상태: {p['implementation_state']}",
          f"- A/B 비교 가드: **{rep['comparability_A_vs_B']['verdict']}** {rep['comparability_A_vs_B']['reasons']}", f"- 진단 기록 수: {rep['records']}", "", "## 구성별 오답 원인(정답형)", ""]  # fmt: skip
    for k, v in sorted(rep["by_arm"].items()):
        names = {c.value for c in Cause}
        causes = {c: n for c, n in v.items() if c in names and c != "CORRECT"}
        flags = {c: n for c, n in v.items() if c not in names and c not in ("n", "failed")}
        L.append(f"- `{k}`: n={v['n']}, 오답={v['failed']}, 원인={causes}, 플래그={flags}")
    L += ["", "## 단계별 필수 사실(최종 vs 조립 전 vs 후보 풀)", ""]
    for k, m in sorted(rep["stage_metrics"].items()):
        L.append(
            f"- `{k}`: 사실 {m['facts_total']} 중 풀 {m['pool_facts_present']} / 조립 전 {m['pre_context_facts_present']} / 최종 {m['final_context_facts_present']}, 페이지 Hit 최종 {m['final_context_page_hit']}/{m['answerable_n']}"
        )
    L += ["", "## 정답 쪽이 슬롯으로만 도착한 질문(F14류 규칙의 회귀 위험 후보, 확정 아님)", ""]
    L += [
        f"- {r['qid']}: {r['risk']}, 마지막 자리에만: {r['arms_only_last_slot']}, 앞 순위에도: {r['arms_also_earlier']}"
        for r in rep["slot_arrival_risk(QSG)"]
    ]
    pr = rep["pairs_B_R3_vs_U1"]
    L += [
        "",
        f"## B R3-ADAPT-RR vs AF-U1-LITE-SEL 점수 차이 문항 (비교 가드 {pr['comparability']['verdict']}: {pr['comparability']['reasons']})",
        "",
    ]
    L += [
        f"- {x['qid']}: 점수 {x['answer_score_R3_vs_U1']}, 최종 사실 {x['final_facts_R3_vs_U1']}, 풀 사실 {x['pool_facts_R3_vs_U1']} → {x['classification']}"
        for x in pr["differing_questions"]
    ]
    L += ["", "## 미측정", ""] + [f"- {x}" for x in rep["not_measured"]]
    return "\n".join(L) + "\n"


def make_registration(components: dict) -> dict:
    """구성 파일들의 SHA-256 로 등록 키를 만든다 — 같은 원본을 다시 수집하면 같은 키 → 중복 등록 차단."""
    key = sha256_bytes(json.dumps(components, sort_keys=True).encode())
    return {
        "format": REGISTRATION_FORMAT,
        "key": key,
        "components": components,
        "state": "VALIDATED_READ_ONLY",
    }


_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def safe_name(name):
    if not _SAFE.match(name):
        raise ValueError("unsafe_name")
    return name
