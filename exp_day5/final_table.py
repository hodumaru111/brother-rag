"""구성별 최종 비교표(의미 채점 캐시 재사용): Answer·Evidence·Composite·거부·거짓 답변·토큰 구성·P95 지연·독립 2회 최저점.

    python -m exp_day5.final_table --eval <eval.jsonl> --env-file <.env> label=<records 폴더>[,<폴더>...] ...

records 폴더: brag.run 산출(또는 api_replay --out 으로 API 변환을 거친 기록). 같은 라벨의 여러 폴더는 독립 반복으로 보고,
Composite(최저점)은 문항별로 두 회차의 최저 Answer·Evidence 로 계산한다(공식 Day-4 규칙의 내부 근사, 공식 점수 아님).
- 부당 거부: 정답형인데 거부 / 정상 거부: 근거 없음 문항에서 거부 / 거짓 답변: 근거 없음 문항에서 답함.
- 토큰: 질문 분해(rewrite) + 생성 입력 + 생성 출력(+기타). 캐시 적중 호출은 제외.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

from .suff_audit import load_eval, load_records, score_item


def p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(0.95 * len(xs)))] if xs else 0.0


def summarize(items: dict, grader, dirs: list[Path]) -> dict:
    """한 구성(여러 독립 회차)의 지표를 dict 로 계산한다. 회차별 값은 draws 에 담는다."""
    runs = []
    for d in dirs:
        recs = {q: r for q, r in load_records(Path(d)).items() if q in items}
        runs.append((recs, grader.grade_run(items, recs)))
    comps, rows, draws = [], {}, []
    unj = norm = false = 0
    tok = {"dec": 0, "in": 0, "out": 0, "oth": 0}
    lat: list[float] = []
    n_rec = 0
    for recs, sem in runs:
        ans, evi = [], []
        d_unj = d_norm = d_false = 0
        for q, r in recs.items():
            it = items[q]
            s = score_item(it, r)
            a_q = sem.get(q)
            if a_q is not None:
                ans.append(a_q)
            if it["answerable"]:
                e_q = s["evidence"] if s["evidence"] is not None else 0.0
                evi.append(e_q)
                d_unj += r["status"] == "insufficient_evidence"
            else:
                e_q = None
                d_norm += r["status"] == "insufficient_evidence"
                d_false += r["status"] == "answered"
            rows.setdefault(q, []).append((a_q, e_q))
            n_rec += 1
            for c in r.get("llm_calls", []):
                if c.get("cached"):
                    continue
                i, o = c.get("input_tokens", 0), c.get("output_tokens", 0)
                if c.get("purpose") == "rewrite":
                    tok["dec"] += i + o
                elif c.get("purpose") == "generate":
                    tok["in"] += i
                    tok["out"] += o
                else:
                    tok["oth"] += i + o
            if r.get("latency_ms"):
                lat.append(r["latency_ms"] / 1000)
        unj += d_unj
        norm += d_norm
        false += d_false
        comps.append(100 * (0.7 * statistics.mean(ans) + 0.3 * statistics.mean(evi)))
        draws.append(
            {
                "n": len(recs),
                "answer_sem": statistics.mean(ans),
                "evidence": statistics.mean(evi),
                "composite": comps[-1],
                "unjust_refusal": d_unj,
                "normal_refusal": d_norm,
                "false_answer": d_false,
            }
        )
    mins_a, mins_e = [], []
    for v in rows.values():
        aa = [x[0] for x in v if x[0] is not None]
        ee = [x[1] for x in v if x[1] is not None]
        if aa:
            mins_a.append(min(aa))
        if ee:
            mins_e.append(min(ee))
    a_all = [x for _, s in runs for x in s.values() if x is not None]
    e_all = [v[1] for vs in rows.values() for v in vs if v[1] is not None]
    k = len(runs)
    return {
        "runs": k,
        "n": len(rows),
        "answer_sem": statistics.mean(a_all),
        "evidence": statistics.mean(e_all),
        "composite": statistics.mean(comps),
        "composite_min_of_runs": 100
        * (0.7 * statistics.mean(mins_a) + 0.3 * statistics.mean(mins_e)),
        "unjust_refusal_per_run": unj / k,
        "normal_refusal_per_run": norm / k,
        "false_answer_per_run": false / k,
        "tokens_per_q": {
            "total": sum(tok.values()) / n_rec,
            "decompose": tok["dec"] / n_rec,
            "gen_input": tok["in"] / n_rec,
            "gen_output": tok["out"] / n_rec,
            "other": tok["oth"] / n_rec,
        },
        "p95_latency_s": p95(lat),
        "draws": draws,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(".cache/suff/grade_cache.jsonl"))
    ap.add_argument("--only", help="쉼표로 구분한 qid 만 집계")
    ap.add_argument("arms", nargs="+")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .llm_grade import Grader

    items = load_eval(a.eval)
    if a.only:
        keep = set(a.only.split(","))
        items = {q: it for q, it in items.items() if q in keep}
    g = Grader("configs/base.yaml", a.cache, 6)
    print(
        f"{'구성':16}{'회':>2}{'n':>4}{'Answer':>7}{'Evid':>6}{'Comp':>6}{'최저점':>6}{'부당거부':>5}{'정상거부':>5}{'거짓답':>5}"
        f"{'tok/q':>7}{'(분해':>6}{'입력':>6}{'출력)':>6}{'P95s':>6}"
    )
    for spec in a.arms:
        label, _, dirs = spec.partition("=")
        s = summarize(items, g, [Path(d) for d in dirs.split(",")])
        t = s["tokens_per_q"]
        print(
            f"{label:16}{s['runs']:2d}{s['n']:4d}{s['answer_sem']:7.3f}{s['evidence']:6.3f}{s['composite']:6.1f}"
            f"{s['composite_min_of_runs']:6.1f}{s['unjust_refusal_per_run']:5.1f}{s['normal_refusal_per_run']:5.1f}{s['false_answer_per_run']:5.1f}"
            f"{t['total']:7.0f}{t['decompose']:6.0f}{t['gen_input']:6.0f}{t['gen_output']:6.0f}{s['p95_latency_s']:6.1f}"
        )
    print(f"(채점 호출 비용 ${g.cost:.4f}; 부당거부·정상거부·거짓답은 회차 평균 건수)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
