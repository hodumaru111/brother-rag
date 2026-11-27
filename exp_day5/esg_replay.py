"""A1(attach) 짝지은 재생: 기존 실행 기록의 답변에 기준·각주를 덧붙인 복사본을 만든다(생성 호출 0).

    python -m exp_day5.esg_replay --run <기존 run 폴더> --chunks <청크 jsonl> --facts <facts.jsonl> --out <새 폴더>

같은 답변 ± 덧붙임이므로 생성 변동 없이 A1 의 효과(채점기 기준)를 짝지어 비교할 수 있다. 새 폴더에는 records.jsonl 만 쓴다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .suff_gen import ESG, load


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, action="append", required=True)
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    index, texts = load(a.facts, a.chunks)
    esg = ESG(index, attach=True, repair=False)
    a.out.mkdir(parents=True, exist_ok=True)
    n = changed = 0
    with (a.out / "records.jsonl").open("w", encoding="utf-8") as f:
        for ln in (a.run / "records.jsonl").read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            n += 1
            if r["status"] == "answered":
                new, legends = esg.attach_basis(r["answer"], r.get("citations", []), texts)
                changed += new != r["answer"] or bool(legends)
                r["answer"] = new
                r["citations"] = list(r.get("citations", [])) + legends
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{n}건 중 {changed}건에 기준·각주 덧붙임 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
