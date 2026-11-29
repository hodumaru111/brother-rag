"""E-04 진단 리포트(오프라인, API 호출 0): 저장된 실행 기록 → 거부 정책 분류(refusal_taxonomy) + 추가 주장 진단(extra_facts).

    python -m exp_day5.e04_report --eval <eval.jsonl> --run <api 변환 run 폴더> [--run ...] --chunks <청크 jsonl> \
        --grade-cache <grade_cache.jsonl> [--legacy-cache] [--sidecar <qid→answer_scope JSON>] --out <결과 JSON>

채점 점수는 **채점 캐시에서 조회만** 한다(offline Grader). 새 채점 계약으로 채점한 적 없는 답변은 점수 None(unscored)이며 호출하지 않는다.
--legacy-cache 로 옛 형식 캐시를 읽으면 결과는 역사적 재현이다(새 strict 점수 아님). 모든 수치는 진단용이며 측정 완료한 성능 결과가 아니다.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from . import extra_facts as xf
from . import paired_stats as ps
from . import refusal_taxonomy as tx
from .suff_audit import load_eval, load_records


def cached_scores(grader: Any, items: dict, recs: dict) -> dict[str, float | None]:
    """grade_run 과 같은 규칙으로 점수를 만들되 판정 호출 없이 캐시만 본다(Miss 는 None)."""
    out: dict[str, float | None] = {}
    for q, r in recs.items():
        it = items.get(q)
        if it is None:
            continue
        refused = r["status"] == "insufficient_evidence"
        if not it["answerable"]:
            out[q] = 1.0 if refused else 0.0
        elif r["status"] != "answered" or refused or not (r.get("answer") or "").strip():
            out[q] = 0.0
        elif not (it.get("key_facts") or []):
            out[q] = None
        else:
            kind = grader.cached(it, r["answer"])
            if kind == "new":
                out[q] = grader.cache[grader.identity(it, r["answer"])]["answer_score"]
            elif kind == "legacy":
                from .llm_grade import _key

                out[q] = grader._legacy[_key(it["question"], r["answer"])]["answer_score"]
            else:
                out[q] = None
    return out


def load_trace(run: Path) -> dict[str, dict]:
    for d in (run, run.parent if run.name == "api" else run):
        f = d / "trace.jsonl"
        if f.exists():
            return {
                t["qid"]: t
                for t in (
                    json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()
                )
            }
    return {}


def report(
    items: dict,
    recs: dict,
    scores: dict,
    chunk_text,
    *,
    traces: dict | None = None,
    sidecar: dict | None = None,
    judge=None,
) -> dict[str, Any]:
    return {
        "taxonomy": {
            k: v
            for k, v in tx.taxonomy_table(
                items, recs, scores, sidecar=sidecar, traces=traces
            ).items()
            if k != "rows"
        },
        "taxonomy_rows": tx.taxonomy_table(items, recs, scores, sidecar=sidecar, traces=traces)[
            "rows"
        ],
        "extra_facts": {
            k: v
            for k, v in xf.extra_facts_report(
                items, recs, chunk_text, answer_scores=scores, judge=judge
            ).items()
            if k != "per_question"
        },
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, action="append", required=True)
    ap.add_argument(
        "--base-run",
        type=Path,
        action="append",
        default=[],
        help="기준 arm 의 독립 회차 폴더(반복 가능). 주면 --run(비교 arm 회차들)과 문항 단위 대응 비교를 낸다(참고용)",
    )
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--grade-cache", type=Path, required=True)
    ap.add_argument("--legacy-cache", action="store_true")
    ap.add_argument("--sidecar", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    from brag.generate.store import ChunkStore

    from .llm_grade import Grader

    items = load_eval(a.eval)
    store = ChunkStore.from_jsonl(a.chunks)
    sidecar = json.loads(a.sidecar.read_text(encoding="utf-8")) if a.sidecar else None
    g = Grader("configs/base.yaml", a.grade_cache, offline=True, legacy_ok=a.legacy_cache)

    def chunk_text(cid: str) -> str | None:
        c = store.get(cid)
        return c.text if c is not None else None

    out = {
        "mode": "HISTORICAL_REPLAY(legacy cache)"
        if a.legacy_cache
        else "new-contract cache lookup",
        "validated": False,
        "note": "진단 리포트 — 성능 측정 결과 아님. 채점은 캐시 조회만, 유료 호출 0",
        "runs": {},
    }
    for run in a.run:
        recs = load_records(run)
        out["runs"][str(run)] = report(
            items,
            recs,
            cached_scores(g, items, recs),
            chunk_text,
            traces=load_trace(run),
            sidecar=sidecar,
        )
    if a.base_run:
        # 문항 단위 대응 비교(참고용): 반복 회차는 문항별로 접어 한 값으로 — 반복 수를 문항 수로 세지 않는다
        def tables(runs):
            ts = []
            for run in runs:
                recs = load_records(run)
                ts.append(
                    tx.taxonomy_table(
                        items,
                        recs,
                        cached_scores(g, items, recs),
                        sidecar=sidecar,
                        traces=load_trace(run),
                    )
                )
            return ts

        out["paired_vs_base"] = ps.paired_report(tables(a.base_run), tables(a.run))
    text = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    t = {k: v["taxonomy"]["counts"] for k, v in out["runs"].items()}
    print(json.dumps(t, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
