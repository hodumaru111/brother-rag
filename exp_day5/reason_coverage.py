"""결정론 추론 엔진의 적용 범위 측정(API 0): 평가셋별로 적용/fallback 문항 수와 사유를 낸다.

python -m exp_day5.reason_coverage --facts <facts.jsonl> --eval <jsonl> [--eval <jsonl> ...] [--list]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from brag.models import in_scope_codes
from brag.reason.hook import Reasoner


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", required=True)
    ap.add_argument("--eval", action="append", required=True)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    for path in a.eval:
        r = Reasoner({"facts": a.facts, "add_sources": False})
        why = Counter()
        n = 0
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            it = json.loads(ln)
            n += 1
            prepared, tr = r.prepare(
                it["question"], in_scope_codes(it["question"]), [], [], lambda _c: None
            )
            why["적용" if prepared else tr["reason"]] += 1
            if a.list and prepared:
                print(
                    f"  {it['qid']} {tr['kind']}/{tr['op']} {tr['clauses']} | {it['question'][:60]}"
                )
        print(
            f"{Path(path).name}: n={n} 적용 {why['적용']} ({why['적용'] / n:.0%}) fallback {dict(why)}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
