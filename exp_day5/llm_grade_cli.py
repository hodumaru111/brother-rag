"""선택한 실행 기록을 의미 채점해 Answer(의미)·Evidence(쪽 대리)·Composite 대리를 낸다.

    python -m exp_day5.llm_grade_cli --index .cache/suff/runs_index.json --pick "config@started_prefix" ... \
        --env-file C:/dev/brother-rag/.env --out .cache/suff/graded.json [--limit N]

--pick 형식: 구성이름 앞부분@시작시각 앞부분 (예: live_AF-07d.yaml@2026-11-25T18). 같은 항목이 여럿이면 모두 채점한다.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from .suff_audit import load_eval, load_records, score_item


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=Path, required=True)
    ap.add_argument("--pick", action="append", required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base-config", default="configs/base.yaml")
    ap.add_argument("--cache", type=Path, default=Path(".cache/suff/grade_cache.jsonl"))
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .llm_grade import Grader

    g = Grader(a.base_config, a.cache, a.workers)
    idx = json.loads(a.index.read_text(encoding="utf-8"))
    results = json.loads(a.out.read_text(encoding="utf-8")) if a.out.exists() else {}
    for pick in a.pick:
        cfg, _, started = pick.partition("@")
        for r in idx:
            if not r["config"].startswith(cfg) or not r["started"].startswith(started):
                continue
            name = f"{r['config']}@{r['started']}#{Path(r['run_dir']).name[-8:]}"
            items = load_eval(Path(r["eval"]))
            recs = load_records(Path(r["run_dir"]))
            sem = g.grade_run(items, recs)
            per = {q: score_item(items[q], recs.get(q)) for q in sem}
            A = [v for v in sem.values() if v is not None]
            ans = [q for q in sem if items[q]["answerable"]]
            E = [per[q]["evidence"] for q in ans if per[q]["evidence"] is not None]
            Am, Em = statistics.mean(A), statistics.mean(E)
            results[name] = {
                "eval": r["eval"],
                "n": len(sem),
                "answer_sem": round(Am, 3),
                "evidence_proxy": round(Em, 3),
                "composite": round(100 * (0.7 * Am + 0.3 * Em), 1),
                "per_q": {
                    q: {
                        "answer": sem[q],
                        "evidence": per[q]["evidence"],
                        "status": per[q]["status"],
                    }
                    for q in sem
                },
            }
            print(
                f"{name[:70]:70} n={len(sem):3d} A_sem={Am:.3f} E={Em:.3f} Comp={100 * (0.7 * Am + 0.3 * Em):5.1f}  (누적 채점비용 ${g.cost:.4f})",
                flush=True,
            )
            a.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"채점 토큰 입력 {g.tokens[0]} 출력 {g.tokens[1]} 비용 ${g.cost:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
