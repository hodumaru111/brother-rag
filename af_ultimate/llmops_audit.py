"""LLMOps 감사 — 기존 실행 기록(records.jsonl·trace.jsonl·checkpoint.jsonl)만 읽는다(API·임베딩 0). 지속 모니터링용으로
문항별 지표를 `llmops_metrics.v1` JSONL 로 쓰고 팔(arm)별로 요약한다. 새 실행 폴더에도 그대로 다시 돌릴 수 있다.

사용: python -m af_ultimate.llmops_audit <출력 폴더> --sessions <세션 폴더> [...] [--graded graded.json] [--profile-sets DEV30,DRAFT10]

실측/추정 구분(각 필드 이름에 표시):
- measured  : 공급자 usage(token_source=measured)의 호출 수·입력/출력 토큰·지연·재시도(attempt>0)·오류, trace 의 실제 생성 근거 ID
- tagged    : 청크 메타데이터(applicable_models)로 판정한 대상 외 모델 혼입 — 태그 품질에 의존
- text      : 근거 본문으로 계산한 줄 중복률(실제 전달 본문, 단 근거 전용 단위 본문을 찾지 못하면 unresolved 로 제외)
- heuristic : 질문 핵심어가 하나도 없는 근거(질문 무관 '검수 후보'), 반복 호출 후보 — 사람이 검수할 목록이지 판정이 아님
- gold      : 정답 쪽·핵심 사실·절차 회수(평가셋 Gold 로 채점, 런타임에는 쓰지 않음)
- UNMEASURED: 호출별 정확도 기여도(호출 단위 제거 실험이 없음), cached input tokens(공급자가 보고하지 않으면 확인 불가)
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from af_ultimate import ablate as AB
from af_ultimate import evalsets
from af_ultimate.assembler import Assembler, Unit
from af_ultimate.k_audit import dup_rate
from af_ultimate.r_study import REPO, WORK
from af_ultimate.relidx import RelIndex
from af_ultimate.text import norm

SCHEMA = "llmops_metrics.v1"


def _jl(p):
    return (
        [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()] if os.path.isfile(p) else []
    )


def load_records(sessions, work_af_generation=None):
    """세션 checkpoint 가 가리키는 기록만 모은다(af_grade/load.py 와 같은 규칙, 경로 하드코딩 없음)."""
    out = {}
    for s in sessions:
        for c in _jl(os.path.join(s, "checkpoint.jsonl")):
            cands = [os.path.join(s, "executor_out", "af_generation", c["live_dir"])]
            if work_af_generation:
                cands.append(os.path.join(work_af_generation, c["live_dir"]))
            d = next((p for p in cands if os.path.isdir(p)), None)
            if not d:
                continue
            for r in glob.glob(os.path.join(d, "runs", "*", "records.jsonl")):
                tr = {t["qid"]: t for t in _jl(os.path.join(os.path.dirname(r), "trace.jsonl"))}
                for x in _jl(r):
                    if x["run_id"] == c["brag_run_id"] and x["qid"] == c["qid"]:
                        out[(c["arm"], c["qid"])] = {
                            "rec": x,
                            "trace": tr.get(c["qid"], {}),
                            "session": os.path.basename(s),
                        }
    return out


def gold_items(sets):
    """평가셋 파일(저장소·AF_EVAL_DIR)에서 질문·정답 쪽·핵심 사실·유형."""
    d = evalsets.eval_dir()
    items = {}
    for n in sets:
        p = evalsets.path_of(n, d)
        for r in evalsets._jsonl(p):
            items[r["qid"]] = {
                "set": n,
                "question": r["question"],
                "answerable": r.get("answerable", True),
                "groups": [[(g["document_id"], g["page"])] for g in r.get("gold_evidence") or []],
                "meta": {"cat": r.get("category", "?"), "facts": r.get("key_facts") or []},
                "models": r.get("target_models") or [],
            }
    return items


# 같은 청크 ID(예: 'doc:p3:0001')라도 청크 세대마다 본문이 다르다(AF 부모 단위 ≠ C0 조각 ≠ C1). 구성(arm) 계열별로 본문 사전을 분리한다.
ARM_FAMILY = {"C0-121": "C0", "C2-121": "C0", "C1-121": "C1", "C1C2-121": "C1"}  # 그 외 arm 은 AF
FAMILY_STORE = {
    "C0": "data/processed/chunks_sub400o3p_tf.jsonl",
    "C1": "data/processed/chunks_c1.jsonl",
}


def text_lookup(family="AF", rel=None):
    """(rel, 본문 사전). AF=rel.ev+근거 전용 단위, C0/C1=근거 전용 단위+해당 세대 청크 저장소(저장소 파일이 없으면 None=미측정)."""
    rel = rel or RelIndex(WORK, REPO)
    eo, amb = (
        rel.evidence_only_index()
    )  # 근거 전용 단위 본문 복원(결정적 생성). 충돌 ID 는 제외 → unresolved/ambiguous 로 집계
    eo_ok = {k: v for k, v in eo.items() if k not in amb}
    if family == "AF":
        return rel, {**rel.ev, **eo_ok}
    p = REPO / FAMILY_STORE[family]
    if not p.is_file():
        return rel, None
    from brag.generate.store import ChunkStore

    return rel, {**eo_ok, **ChunkStore.from_jsonl(p)._by_id}


def analyze(recs, items, graded=None):
    rel, _ = text_lookup("AF")
    lookups = {"AF": text_lookup("AF", rel)[1]}
    for fam in FAMILY_STORE:
        lookups[fam] = text_lookup(fam, rel)[1]
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    rows = []
    for (arm, qid), v in sorted(recs.items()):
        rec, tr = v["rec"], v["trace"]
        it = items.get(qid)
        by = lookups[ARM_FAMILY.get(arm, "AF")]
        if by is None:
            continue  # 해당 청크 세대 파일 없음 → 행을 만들지 않음(미측정)
        ids = tr.get("af_ultimate_context") or (
            tr.get("context", [])
            + [i for i in tr.get("extra_rows", []) if i not in tr.get("context", [])]
        )
        units = [Unit(chunk=by[i]) for i in ids if i in by]
        unresolved = [i for i in ids if i not in by]
        calls = rec.get("llm_calls") or []
        per = defaultdict(lambda: Counter())
        for c in calls:
            p = per[c.get("purpose", "?")]
            p["calls"] += 1
            p["retry_calls"] += int((c.get("attempt") or 0) > 0)
            p["error_calls"] += int(bool(c.get("error")))
            if c.get("token_source") == "measured":
                p["in_tokens_measured"] += c.get("input_tokens") or 0
                p["out_tokens_measured"] += c.get("output_tokens") or 0
            else:
                p["calls_unmeasured_tokens"] += 1
            p["latency_ms"] += c.get("latency_ms") or 0
        qm = list(rec.get("detected_models") or [])
        qtok = Assembler._qtokens(it["question"]) if it else set()
        offtarget = [u.id for u in units if qm and not set(qm) & set(u.chunk.applicable_models)]
        irrelevant = [
            u.id for u in units
            if qtok and not any(t in norm(u.chunk.text) for t in qtok) and not any(m in u.chunk.text for m in qm)
        ]  # fmt: skip
        g = None
        if it and it["answerable"] and it["groups"]:
            q = {"groups": it["groups"]}
            m = AB.measure(q, units, rel, d0, it["meta"], qm)
            g = {
                k: m[k]
                for k in (
                    "hit_any",
                    "full_any",
                    "facts_n",
                    "fact_hit",
                    "kf_n",
                    "kf_cov",
                    "steps_n",
                    "steps_hit",
                )
            }
        repeat = [p for p, c in per.items() if c["calls"] > 1] + (
            ["retry"] if any(c["retry_calls"] for c in per.values()) else []
        )
        if (tr.get("subqueries_dropped") or 0) > 0:
            repeat.append(f"rewrite_subqueries_dropped:{tr['subqueries_dropped']}")
        row = {
            "schema": SCHEMA,
            "arm": arm,
            "qid": qid,
            "set": it["set"] if it else None,
            "run_id": rec.get("run_id"),
            "status": rec.get("status"),
            "measured": {
                "llm_calls_by_purpose": {p: dict(c) for p, c in per.items()},
                "llm_calls_total": len(calls),
                "in_tokens": sum(c["in_tokens_measured"] for c in per.values()),
                "out_tokens": sum(c["out_tokens_measured"] for c in per.values()),
                "cached_input_tokens": "UNMEASURED(공급자 미보고)",
                "latency_ms": rec.get("latency_ms"),
                "context_ids": len(ids),
                "context_unique_ids": len(set(ids)),
                "pipeline_context_ids(pre_hook)": len(tr.get("context", [])),
                "supplemental_rows": len(tr.get("extra_rows", [])),
                "coverage_added": len(tr.get("coverage_added", []) or []),
            },
            "text": {
                "context_chars": sum(len(u.chunk.text) for u in units),
                "dup_line_rate": round(dup_rate(units), 4),
                "unresolved_units": len(unresolved),
            },
            "tagged": {"offtarget_model_units": len(offtarget), "offtarget_ids": offtarget[:5]},
            "heuristic": {
                "no_question_term_units(review)": len(irrelevant),
                "ids": irrelevant[:5],
                "repeat_call_candidates": repeat,
            },
            "gold": g,
            "graded": (graded or {}).get((arm, qid)),
            "per_call_accuracy_contribution": "UNMEASURED(호출 단위 제거 실험 없음)",
        }
        rows.append(row)
    return rows


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def summarize(rows):
    by = defaultdict(list)
    for r in rows:
        by[r["arm"]].append(r)
    out = {}
    for arm, rs in by.items():
        n = len(rs)
        tot = sorted(r["measured"]["in_tokens"] + r["measured"]["out_tokens"] for r in rs)
        top = tot[int(0.9 * n) :] if n else []
        purp = defaultdict(Counter)
        for r in rs:
            for p, c in r["measured"]["llm_calls_by_purpose"].items():
                purp[p].update(c)
        gs = [r["gold"] for r in rs if r["gold"]]
        gr = [r["graded"] for r in rs if r["graded"]]
        ctx = [r["measured"]["context_ids"] for r in rs]
        out[arm] = {
            "n": n,
            "measured": {
                "tokens_per_q_mean": round(sum(tot) / n, 1),
                "tokens_top10pct_mean": round(sum(top) / max(len(top), 1), 1),
                "tokens_top10pct_qids": [r["qid"] for r in sorted(rs, key=lambda r: -(r["measured"]["in_tokens"] + r["measured"]["out_tokens"]))[: max(1, n // 10)]],
                "calls_by_purpose": {p: dict(c) for p, c in purp.items()},
                "calls_per_q_mean": round(sum(r["measured"]["llm_calls_total"] for r in rs) / n, 2),
                "context_ids_mean": round(sum(ctx) / n, 2),
                "context_ids_max": max(ctx),
                "dup_id_q": sum(r["measured"]["context_ids"] != r["measured"]["context_unique_ids"] for r in rs),
            },
            "text": {
                "dup_line_rate_mean": round(sum(r["text"]["dup_line_rate"] for r in rs) / n, 4),
                "unresolved_units_total": sum(r["text"]["unresolved_units"] for r in rs),
            },
            "tagged": {"offtarget_model_units_total": sum(r["tagged"]["offtarget_model_units"] for r in rs),
                       "offtarget_q": sum(r["tagged"]["offtarget_model_units"] > 0 for r in rs)},
            "heuristic": {"no_question_term_units_total": sum(r["heuristic"]["no_question_term_units(review)"] for r in rs),
                          "repeat_call_candidate_q": sum(bool(r["heuristic"]["repeat_call_candidates"]) for r in rs),
                          "repeat_kinds": dict(Counter(k.split(":")[0] for r in rs for k in r["heuristic"]["repeat_call_candidates"]))},
            "gold": {
                "n_answerable": len(gs),
                "hit(OR)": sum(g["hit_any"] for g in gs),
                "full(AND)": sum(g["full_any"] for g in gs),
                "key_fact_recall": round(sum(g["kf_cov"] for g in gs) / max(sum(g["kf_n"] for g in gs), 1), 4),
                "steps": f"{sum(g['steps_hit'] for g in gs)}/{sum(g['steps_n'] for g in gs)}",
            },
            "graded(A_provisional)": {
                "answer_mean": _mean([x["score"] for x in gr]),
                "evidence_mean": _mean([x["ev"] for x in gr]),
                "scored_n": sum(x["score"] is not None for x in gr),
            },
        }  # fmt: skip
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--sessions", nargs="+", required=True)
    ap.add_argument("--work-af-generation", help="세션 밖으로 옮겨진 실행 폴더(af_generation) 위치")
    ap.add_argument("--graded")
    ap.add_argument("--profile-sets", default="DEV30,DRAFT10")
    a = ap.parse_args()
    recs = load_records(a.sessions, a.work_af_generation)
    items = gold_items(a.profile_sets.split(","))
    graded = None
    if a.graded:
        graded = {
            (x["arm"], x["qid"]): {k: x.get(k) for k in ("score", "ev", "status", "reused")}
            for x in json.load(open(a.graded, encoding="utf-8"))
        }
    rows = analyze(recs, items, graded)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "llmops_metrics.v1.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    summ = {"schema": SCHEMA, "records": len(rows), "arms": summarize(rows)}
    (out / "llmops_summary.json").write_text(
        json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(summ, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
