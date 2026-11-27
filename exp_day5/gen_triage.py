"""MAXIMUM30 생성 실패 분류: 근거가 최종 컨텍스트에 있었는데 틀렸는가(생성) / 없었는가(검색·컨텍스트 선택).

    python -m exp_day5.gen_triage --chunks <v3 청크 jsonl> --eval eval/day5_dev_v3.jsonl \
        --run d1=.cache/day5/runs/max30_pd1 [--run d0=...] --out .cache/day5/triage.json

기준: build_evalset 의 checks[(문서, 쪽, 원문 부분 문자열)] — 정답에 필요한 값이 원문에 있는 그대로. 최종 컨텍스트(trace 의 context + extra_rows)
청크 본문에 그 값이 모두 있으면 '컨텍스트 충분(값 기준)'. 이 판정은 값이 있는지만 보며 모델·조건이 맞는지는 보지 않는다(사람 확인 필요).
주의: extra_rows 는 파이프라인에서 질문 관련 줄만 max_chars(300) 로 줄여 넣는다. 트리거 기록에는 줄인 본문이 없어 전체 본문으로 판정하므로
'값은 있으나 줄여서 잘렸을 수 있음'은 trimmed_risk 로 따로 표시한다. 채점기가 아니며 gold 를 바꾸지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .build_evalset import ITEMS, compact
from .dev30_regress import load_run
from .gen_report import gold_numbers

MAX_ROW_CHARS = 300


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", action="append", required=True, help="이름=run폴더")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    chunks = {}
    for ln in a.chunks.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            c = json.loads(ln)
            chunks[c["chunk_id"]] = c
    items = {
        r["qid"]: r
        for r in (
            json.loads(x) for x in a.eval.read_text(encoding="utf-8").splitlines() if x.strip()
        )
    }
    checks = {it["qid"]: it["checks"] for it in ITEMS}
    out: dict[str, dict] = {}
    for spec in a.run:
        name, path = spec.split("=", 1)
        recs, trace = load_run(Path(path))
        rows = {}
        for qid, rec in recs.items():
            it = items[qid]
            tr = trace.get(qid, {})
            ctx = list(tr.get("context", []))
            extra = [c for c in tr.get("extra_rows", []) if c not in ctx]
            ids = ctx + extra
            body_all = compact(" ".join(chunks[c]["text"] for c in ids if c in chunks))
            body_main = compact(" ".join(chunks[c]["text"] for c in ctx if c in chunks))
            subs = [s for _, _, s in checks.get(qid, [])]
            in_ctx = [compact(s) in body_all for s in subs]
            trimmed_risk = any(
                (compact(s) in body_all) and (compact(s) not in body_main)
                and any(c in chunks and len(chunks[c]["text"]) > MAX_ROW_CHARS and compact(s) in compact(chunks[c]["text"]) for c in extra)
                for s in subs
            )  # fmt: skip
            ans = (rec.get("answer") or "").replace(",", "")
            gn = gold_numbers(it.get("gold_answer") or "")
            nr = (sum(n in ans for n in gn) / len(gn)) if (gn and it["answerable"]) else None
            refused = rec["status"] == "insufficient_evidence"
            if not it["answerable"]:
                cat = "OK_REFUSED" if refused else "FALSE_ANSWER_REVIEW"
            elif not subs:
                cat = "NO_CHECKS"
            elif all(in_ctx):
                if refused:
                    cat = "GENERATION_FAILURE(거부)"
                elif nr is not None and nr < 1.0:
                    cat = "GENERATION_FAILURE(값 누락·오답)"
                else:
                    cat = "OK"
            else:
                if refused:
                    cat = "RETRIEVAL_OR_CONTEXT_FAILURE(거부)"
                elif nr is not None and nr < 1.0:
                    cat = "RETRIEVAL_OR_CONTEXT_FAILURE(값 누락)"
                else:
                    cat = "OK_PARTIAL_CONTEXT"
            rows[qid] = {
                "status": rec["status"],
                "num_recall": nr,
                "ctx_has_values": f"{sum(in_ctx)}/{len(in_ctx)}",
                "trimmed_risk": trimmed_risk,
                "category": cat,
            }
        out[name] = rows
    names = list(out)
    print("qid     " + " | ".join(f"{n:34}" for n in names))
    for qid in items:
        cells = []
        for n in names:
            r = out[n].get(qid)
            if not r:
                cells.append(" " * 34)
                continue
            mark = "*" if r["trimmed_risk"] else " "
            rec = "" if r["num_recall"] is None else f" {r['num_recall']:.2f}"
            cells.append(f"{r['category'][:26]:26} {r['ctx_has_values']:>4}{mark}{rec}".ljust(34))
        print(f"{qid} " + " | ".join(cells))
    print("\n* = 값이 보충 칸(300자로 줄어듦) 쪽에만 있어 잘렸을 수 있음")
    if a.out:
        a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
