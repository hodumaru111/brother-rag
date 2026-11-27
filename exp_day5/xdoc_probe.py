"""교차 문서 연결(cross_doc) 오프라인 점검 — 어떤 질문에서 트리거되고 무엇이 연결되는가 (API: 질의 임베딩만).

    python -m exp_day5.xdoc_probe --config configs/experiments/DAY5_v13_bro_v3_d3_xdoc.yaml \
        --eval eval/day5_dev_v3.jsonl [--eval eval/dev_team.jsonl ...] --env-file <.env>

gold 는 '연결된 청크가 정답 쪽을 덮는가' 평가에만 쓰고, 연결 규칙(런타임 코드)은 질문 문장만 본다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from brag.models import in_scope_codes

from .relation_retrieval import PROCEDURE, SOURCE_BROCHURE, SOURCE_MANUAL


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--eval", type=Path, action="append", required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from brag.config import load_config

    from .relation_retrieval import build_retriever

    retr = build_retriever(load_config(a.config))
    rows = []
    for ev in a.eval:
        for ln in ev.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            it = json.loads(ln)
            q = it["question"]
            models = in_scope_codes(q)
            cue = bool(SOURCE_BROCHURE.search(q) and SOURCE_MANUAL.search(q)) or bool(
                PROCEDURE.search(q)
            )
            cells = bool(models and retr.index.cells(q, models))
            links = retr.manual_links(q, models) if models else []
            gold = {(g["document_id"], g["page"]) for g in it.get("gold_evidence", [])}
            linked = [(h.document_id, h.page_start) for h in links]
            rows.append(
                {
                    "file": ev.name,
                    "qid": it["qid"],
                    "models": models,
                    "cue": cue,
                    "cells": cells,
                    "linked": linked,
                    "covers_gold": sorted(set(linked) & gold),
                    "q": q[:70],
                }
            )
    for r in rows:
        if r["linked"] or (r["cue"] and r["cells"]):
            print(
                f"{r['file'][:10]:10} {r['qid']:7} cue={r['cue']!s:5} cells={r['cells']!s:5} linked={r['linked']} gold_hit={r['covers_gold']} | {r['q']}"
            )
    trig = [r for r in rows if r["linked"]]
    print(
        f"\n질문 {len(rows)}건 중 연결 발생 {len(trig)}건; 단서(cue)+셀 있음 {sum(r['cue'] and r['cells'] for r in rows)}건"
    )
    if a.out:
        a.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
