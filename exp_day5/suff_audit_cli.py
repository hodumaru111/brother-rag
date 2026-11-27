"""통합 재채점 표 출력.

    python -m exp_day5.suff_audit_cli --index .cache/suff/runs_index.json [--out .cache/suff/audit_all.json]

index 항목: {"started","n","config","run_dir","eval"}. 같은 평가셋이 아니면 점수를 직접 비교하지 않는다(평가셋 이름·문항 구성을 함께 출력).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .suff_audit import load_eval, load_records, summarize


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    rows = json.loads(a.index.read_text(encoding="utf-8"))
    out = []
    cache: dict[str, dict] = {}
    print(
        f"{'시작':16} {'평가셋(n,정답형,복합%)':26} {'구성':26} {'A':>5} {'E':>5} {'Comp':>5} {'부당거부':>6} {'tok/q':>6}"
    )
    for r in rows:
        ev = r.get("eval")
        if not ev or not Path(ev).exists():
            continue
        items = cache.setdefault(ev, load_eval(Path(ev)))
        try:
            recs = load_records(Path(r["run_dir"]))
        except Exception:  # noqa: BLE001
            continue
        s = summarize(items, recs)
        comp = sum(1 for i in items.values() if i.get("category") == "compound")
        label = f"{Path(ev).parent.name[-14:] if Path(ev).name == 'eval.jsonl' else Path(ev).stem}({len(items)},{sum(i['answerable'] for i in items.values())},{100 * comp // len(items)}%)"
        print(
            f"{r['started']:16} {label:26} {r['config'][:26]:26} {s['all']['answer'] or 0:5.3f} {s['all']['evidence'] or 0:5.3f} "
            f"{s['all']['composite'] or 0:5.1f} {s['all']['unjust_refusal']:6d} {s['tokens']['per_q']:6d}"
        )
        out.append(
            {**r, "summary": {k: v for k, v in s.items() if k != "per"}, "eval_label": label}
        )
    if a.out:
        a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
