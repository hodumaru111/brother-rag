"""여러 실행(구성)을 같은 의미 채점기로 채점해 짝지어 비교한다 (생성 호출 없음, 채점 캐시 재사용).

    python -m exp_day5.suff_compare --eval <eval.jsonl> --env-file C:/dev/brother-rag/.env \
        base=<run폴더>[,<run폴더>...] esg=<run폴더>[,...] [--ref base] [--out out.json]

같은 라벨에 여러 폴더(반복 실행)를 쉼표로 묶으면 문항별 평균으로 합친다. --ref 라벨 대비 문항별 차이의
평균·부트스트랩 95% 구간·개선/악화 문항 수, 토큰/문항, 비용/문항을 출력한다. 증거(E)는 쪽 AND 대리 지표.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from pathlib import Path

from .suff_audit import load_eval, load_records, score_item, usage


def boot(diffs: list[float], n: int = 4000, seed: int = 7) -> tuple[float, float]:
    rnd = random.Random(seed)
    m = len(diffs)
    means = sorted(sum(rnd.choice(diffs) for _ in range(m)) / m for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--ref")
    ap.add_argument("--cache", type=Path, default=Path(".cache/suff/grade_cache.jsonl"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("arms", nargs="+", help="label=dir[,dir...]")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .llm_grade import Grader

    items = load_eval(a.eval)
    g = Grader("configs/base.yaml", a.cache, a.workers)
    arms: dict[str, list[dict]] = {}
    for spec in a.arms:
        label, _, dirs = spec.partition("=")
        runs = []
        for d in dirs.split(","):
            recs = load_records(Path(d))
            sem = g.grade_run(items, recs)
            per = {q: score_item(items[q], recs[q]) for q in sem}
            tok = {q: sum(usage(recs[q])[:2]) for q in sem}
            cost = {q: usage(recs[q])[2] for q in sem}
            runs.append({"sem": sem, "per": per, "tok": tok, "cost": cost, "recs": recs})
        arms[label] = runs
    ref = a.ref or next(iter(arms))

    def qmean(label: str, key: str, fn) -> dict[str, float]:
        out: dict[str, float] = {}
        for q in arms[label][0]["sem"]:
            vals = [fn(r, q) for r in arms[label] if q in r["sem"]]
            vals = [v for v in vals if v is not None]
            if vals:
                out[q] = statistics.mean(vals)
        return out

    def A(r, q):
        return r["sem"][q]

    def E(r, q):
        return r["per"][q]["evidence"] if items[q]["answerable"] else None

    def T(r, q):
        return r["tok"][q]

    def C(r, q):
        return r["cost"][q]

    summary = {}
    print(
        f"{'구성':14} {'runs':>4} {'n':>3} {'A_sem':>6} {'E(page)':>7} {'Comp':>6} {'tok/q':>7} {'$/q':>8}"
    )
    for label in arms:
        am, em = qmean(label, "a", A), qmean(label, "e", E)
        tm, cm = qmean(label, "t", T), qmean(label, "c", C)
        Am = statistics.mean(am.values())
        Em = statistics.mean(em.values())
        summary[label] = {
            "runs": len(arms[label]),
            "n": len(am),
            "answer_sem": Am,
            "evidence": Em,
            "composite": 100 * (0.7 * Am + 0.3 * Em),
            "tok_per_q": statistics.mean(tm.values()),
            "usd_per_q": statistics.mean(cm.values()),
            "per_q_answer": am,
            "per_q_evidence": em,
        }
        print(
            f"{label:14} {len(arms[label]):4d} {len(am):3d} {Am:6.3f} {Em:7.3f} {100 * (0.7 * Am + 0.3 * Em):6.1f} "
            f"{summary[label]['tok_per_q']:7.0f} {summary[label]['usd_per_q']:8.4f}"
        )
    print(f"\n[{ref} 대비 짝지은 차이]  (문항별 평균 후 부트스트랩 95% 구간)")
    for label in arms:
        if label == ref:
            continue
        for name, key in (("A_sem", "per_q_answer"), ("E", "per_q_evidence")):
            r0, r1 = summary[ref][key], summary[label][key]
            qs = [q for q in r1 if q in r0]
            d = [r1[q] - r0[q] for q in qs]
            lo, hi = boot(d)
            up = sum(x > 0.01 for x in d)
            dn = sum(x < -0.01 for x in d)
            print(
                f"{label:14} {name:5} 평균 {statistics.mean(d):+.3f} [{lo:+.3f}, {hi:+.3f}]  n={len(d)}  개선 {up} / 악화 {dn} / 동일 {len(d) - up - dn}"
            )
    print(f"채점 호출 비용 ${g.cost:.4f}")
    if a.out:
        a.out.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
