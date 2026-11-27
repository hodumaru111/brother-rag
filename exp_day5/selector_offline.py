"""요구사항 단위 근거 선택(Coverage-aware·Dynamic Top-K)을 기존 실행 trace 에 오프라인으로 적용해 효과·위험을 본다(API 0).

    python -m exp_day5.selector_offline --eval <eval.jsonl> --run <run 폴더> --chunks <D1 청크> --facts <facts.jsonl> [--coverage] [--dynamic-k] [--keep-head 3]

각 문항: trace 의 최종 컨텍스트(context + extra_rows)와 후보(search_ranked 중 컨텍스트에 없는 것)로 Selector 를 적용한 뒤
요구사항 상태 분포, 추가·제거 청크 수, 숫자 필수 사실 확보율(전/후), 글자 수 변화, 필수 사실 손실 문항을 낸다. 글자 수 변화는 추정이며 실제 생성 성능이 아니다.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter
from pathlib import Path

from brag.generate.store import ChunkStore
from brag.models import in_scope_codes
from brag.reason.select import Selector

from .g1_check import _WORD, _ctx_ids, _texts, error_qids, lexical_retention, load_trace
from .suff_audit import load_eval, load_records
from .suff_funnel import numeric_tokens


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--dynamic-k", action="store_true")
    ap.add_argument("--keep-head", type=int, default=3)
    a = ap.parse_args(argv)
    items, store = load_eval(a.eval), ChunkStore.from_jsonl(a.chunks)
    recs, trace = load_records(a.run), load_trace(a.run)
    skip = error_qids(recs)
    sel = Selector(
        {
            "facts": str(a.facts),
            "coverage": a.coverage,
            "dynamic_k": a.dynamic_k,
            "keep_head": a.keep_head,
        }
    )
    states: Counter = Counter()
    n = applied = added_n = trimmed_n = lost_q = 0
    chars_b, chars_a = [], []
    for qid, it in items.items():
        t = trace.get(qid)
        if t is None or qid in skip or "context" not in t:
            continue
        n += 1
        ctx = [c for i in _ctx_ids(t) if (c := store.get(i)) is not None]
        models = recs[qid].get("detected_models") or in_scope_codes(it["question"])
        reqs, info = sel.requirements(it["question"], models, [])
        states[info.get("reason", "?") if not info.get("applicable") else "적용"] += 1
        new = list(ctx)
        if reqs:
            applied += 1
            if a.coverage:
                cands = [
                    c
                    for i in (t.get("search_ranked") or [])
                    if i not in {x.chunk_id for x in ctx} and (c := store.get(i)) is not None
                ]
                add, _ = sel.coverage_add(reqs, new, cands)
                new += add
                added_n += len(add)
            if a.dynamic_k:
                new, di = sel.trim(reqs, new, bool(info.get("complete")), it["question"])
                trimmed_n += len(di["trimmed"])
        body0 = " ".join(c.text for c in ctx).replace(",", "")
        body1 = " ".join(c.text for c in new).replace(",", "")
        chars_b.append(len(body0))
        chars_a.append(len(body1))
        wb, wn = (
            set(_WORD.findall(" ".join(_texts(store, _ctx_ids(t))))),
            set(_WORD.findall(" ".join(c.text for c in new))),
        )
        for f in it.get("key_facts") or [] if it["answerable"] else []:
            if lexical_retention(f, wb) >= 0.8 and lexical_retention(f, wn) < 0.6:
                lost_q += 1
                print("  어휘 손실:", qid, f[:60])
            toks = numeric_tokens(f)
            if toks and all(x in body0 for x in toks) and not all(x in body1 for x in toks):
                lost_q += 1
                print("  필수 사실 손실:", qid, f[:60])
    print(
        f"{a.run.name[:34]}: {n}문항 | 요구사항 적용 {applied} ({dict(states)}) | coverage 추가 {added_n}청크, dynamic-k 제거 {trimmed_n}청크 | "
        f"컨텍스트 글자 {statistics.mean(chars_b):.0f}→{statistics.mean(chars_a):.0f} ({statistics.mean(chars_a) / statistics.mean(chars_b) - 1:+.1%}) | 필수 사실 손실 {lost_q}"
    )
    return 1 if lost_q else 0


if __name__ == "__main__":
    sys.exit(main())
