"""결정론 추론 실행 기록 요약(API 0): 적용/fallback 문항 수, 토큰(질문 분해·생성 입력·출력) 비교, 적용 문항 판정 상태.

    python -m exp_day5.reason_report --label base=<run>[,<run>] --label reason=<run>[,<run>] [--only qid,qid,...]

trace.jsonl 의 reason 항목과 records.jsonl 의 llm_calls(purpose별 입력·출력 토큰)를 쓴다. 같은 문항 집합끼리만 비교한다.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def load(run: Path):
    recs = {
        json.loads(x)["qid"]: json.loads(x)
        for x in (run / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    tr = {}
    tf = run / "trace.jsonl"
    if tf.exists():
        tr = {
            json.loads(x)["qid"]: json.loads(x)
            for x in tf.read_text(encoding="utf-8").splitlines()
            if x.strip()
        }
    return recs, tr


def tokens(rec: dict) -> dict:
    out = {"decompose_in": 0, "decompose_out": 0, "gen_in": 0, "gen_out": 0, "other": 0}
    for c in rec.get("llm_calls", []):
        if c.get("cached"):
            continue
        i, o = c.get("input_tokens", 0), c.get("output_tokens", 0)
        p = c.get("purpose", "")
        if p == "rewrite":
            out["decompose_in"] += i
            out["decompose_out"] += o
        elif p in ("answer", "generate", "gen"):
            out["gen_in"] += i
            out["gen_out"] += o
        else:
            out["other"] += i + o
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", action="append", required=True)
    ap.add_argument("--only")
    a = ap.parse_args(argv)
    only = set(a.only.split(",")) if a.only else None
    for spec in a.label:
        label, _, dirs = spec.partition("=")
        tot = Counter()
        n = 0
        why = Counter()
        for d in dirs.split(","):
            recs, tr = load(Path(d))
            for q, r in recs.items():
                if only and q not in only:
                    continue
                n += 1
                for k, v in tokens(r).items():
                    tot[k] += v
                rs = tr.get(q, {}).get("reason")
                if rs is not None:
                    why["적용" if rs.get("applicable") else rs.get("reason", "?")] += 1
        tq = {k: v / max(1, n) for k, v in tot.items()}
        total = sum(tq.values())
        print(
            f"{label:10} n={n:3d} 토큰/문항 합계 {total:6.0f} = 분해 {tq['decompose_in'] + tq['decompose_out']:5.0f} "
            f"+ 생성입력 {tq['gen_in']:5.0f} + 출력 {tq['gen_out']:4.0f} + 기타 {tq['other']:4.0f}"
            + (f" | 추론 {dict(why)}" if why else "")
        )
    _ = statistics
    return 0


if __name__ == "__main__":
    sys.exit(main())
