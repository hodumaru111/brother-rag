"""DEV30(v2 gold) 회귀 분석 도구: 기준선(#129 데이터) 대비 D0/D1(/D2) 의 문항별 차이를 단계별로 보여 준다.

    python -m exp_day5.dev30_regress --eval eval/dev_team.jsonl --base .cache/day5/runs/dev30_pbase \
        --cmp d1=.cache/day5/runs/dev30_pd1 --cmp d0=.cache/day5/runs/dev30_pd0 [--only T-003 T-0xx] [--full]

단계: 검색 후보(search_ranked) → 모델 필터 뒤 후보(candidates) → 최종 컨텍스트(context+extra_rows) → 인용(citations)
정답 쪽(gold_evidence)이 어느 단계까지 살아 있는지, 신규 브로슈어 청크가 어디에 들어왔는지를 본다. 채점은 하지 않는다.
gold 는 분석에만 쓰고 gold 를 현재 모델 답변에 맞춰 바꾸지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_run(d: Path):
    sub = next(p for p in d.iterdir() if p.is_dir())
    recs = {}
    for ln in (sub / "records.jsonl").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            r = json.loads(ln)
            recs[r["qid"]] = r
    trace = {}
    tf = sub / "trace.jsonl"
    if tf.exists():
        for ln in tf.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                t = json.loads(ln)
                trace[t["qid"]] = t
    return recs, trace


def pg(cid: str) -> tuple[str, int]:
    doc, p, _ = cid.split(":")
    return doc, int(p[1:])


def stage_pages(ids, gold):
    s = {pg(c) for c in ids}
    return [g in s for g in gold]


def summarize(rec, tr, gold):
    ctx = list(tr.get("context", [])) + [
        c for c in tr.get("extra_rows", []) if c not in tr.get("context", [])
    ]
    cites = rec.get("citations", [])
    return {
        "status": rec["status"],
        "n_cite": len(cites),
        "cite_pages": sorted({pg(c) for c in cites}),
        "gold_in_search": stage_pages(tr.get("search_ranked", []), gold),
        "gold_in_candidates": stage_pages(tr.get("candidates", []), gold),
        "gold_in_context": stage_pages(ctx, gold),
        "gold_in_cites": stage_pages(cites, gold),
        "bro_in_context": [c for c in ctx if c.startswith("bro_")],
        "bro_in_cites": [c for c in cites if c.startswith("bro_")],
        "answer": rec.get("answer") or "",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--cmp", action="append", required=True, help="이름=run폴더")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--full", action="store_true", help="답변 전문 출력")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    items = {}
    for ln in a.eval.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            r = json.loads(ln)
            items[r["qid"]] = r
    brecs, btr = load_run(a.base)
    runs = {n: load_run(Path(p)) for n, p in (s.split("=", 1) for s in a.cmp)}
    result = {}
    for qid, it in items.items():
        if a.only and qid not in a.only:
            continue
        gold = [(g["document_id"], g["page"]) for g in it.get("gold_evidence", [])]
        row = {
            "gold": gold,
            "answerable": it["answerable"],
            "base": summarize(brecs[qid], btr.get(qid, {}), gold),
        }
        for n, (recs, trs) in runs.items():
            if qid in recs:
                row[n] = summarize(recs[qid], trs.get(qid, {}), gold)
        result[qid] = row

    def differs(row):
        b = row["base"]
        for n in runs:
            c = row.get(n)
            if c and (
                c["status"] != b["status"]
                or set(c["cite_pages"]) != set(b["cite_pages"])
                or c["bro_in_cites"]
            ):
                return True
        return False

    for qid, row in result.items():
        if not (a.only or differs(row)):
            continue
        print(f"\n=== {qid} gold={row['gold']} answerable={row['answerable']}")
        for n in ["base", *runs]:
            c = row.get(n)
            if not c:
                continue
            print(
                f"  {n:5} {c['status'][:12]:12} cites={c['cite_pages']} gold@search/cand/ctx/cite="
                f"{c['gold_in_search']}/{c['gold_in_candidates']}/{c['gold_in_context']}/{c['gold_in_cites']} bro_ctx={len(c['bro_in_context'])} bro_cite={len(c['bro_in_cites'])}"
            )
            if a.full:
                print("        답:", c["answer"][:600].replace("\n", " "))
    if a.out:
        a.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
