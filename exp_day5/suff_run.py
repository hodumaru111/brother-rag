"""ESG 층을 켠 상태로 brag.run 을 실행한다.

    python -m exp_day5.suff_run --config <yaml> --eval <jsonl> --out <dir> --esg attach,repair \
        --facts .cache/day5/build/facts.jsonl --chunks <v3 청크 jsonl> [--env-file <.env>] [--limit N]

--esg 가 비어 있거나 'none' 이면 기준선과 동일하게 실행한다(층을 설치하지 않는다).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--eval", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--esg", default="none")
    ap.add_argument("--facts", type=Path)
    ap.add_argument("--chunks", type=Path, action="append")
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--limit", type=int)
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    esg = None
    flags = {x for x in a.esg.split(",") if x and x != "none"}
    if flags:
        from .suff_gen import ESG, install, load

        index, texts = load(a.facts, a.chunks)
        esg = ESG(
            index,
            attach="attach" in flags,
            repair="repair" in flags,
            checklist="checklist" in flags,
            subq="subq" in flags,
        )
        install(esg, texts)
    from brag.run import run

    run_dir = run(a.config, a.eval, a.out, a.limit)
    if esg is not None:
        (Path(run_dir) / "esg_stats.json").write_text(
            json.dumps({"flags": sorted(flags), **esg.stats}, ensure_ascii=False), encoding="utf-8"
        )
        print("ESG", esg.stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
