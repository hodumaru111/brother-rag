"""평가 하네스 ↔ 운영 API 변환 동치 점검(생성 호출 0): 저장된 원본 기록을 동반 근거 켠/끈 변환으로 다시 만들어 Evidence·Composite 차이를 낸다.

    python -m exp_day5.companion_check --root .cache/final/full --arm v16 --config configs/final_preparation/bge_v16.yaml --out result.json

운영 서버는 api.companion_footnotes(기본 꺼짐)일 때만 동반 근거를 붙인다. 후보 설정이 이를 켜지 않으면 평가의 'api' 점수는 운영 응답보다 높게 나온다.
답변의 ESG 각주 덧붙임(optimization.footnote_attach)은 파이프라인이 답변에 이미 넣으므로 변환에서 다시 붙이지 않는다(attach=False 가 운영과 같다).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .final_live import SETS, rows
from .final_table import summarize


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--arm", default="v16")
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--env-file", default="C:/dev/brother-rag/.env")
    a = ap.parse_args(argv)
    from dotenv import load_dotenv

    from brag.config import load_config
    from brag.generate.store import ChunkStore

    from .api_replay import api_record
    from .llm_grade import Grader

    load_dotenv(a.env_file, override=False)
    cfg = load_config(a.config)
    store = ChunkStore.from_jsonl(cfg["data"]["chunks"])
    out: dict = {"config_companion_footnotes": bool(cfg["api"].get("companion_footnotes", False))}
    work = a.out.parent / "companion_work"
    for name, path in SETS.items():
        items = {r["qid"]: r for r in rows(Path(path))}
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        g = Grader("configs/base.yaml", a.root / f"grade_cache_{digest}.jsonl", 4)
        dirs: dict[str, list[Path]] = {"companion_on": [], "companion_off": []}
        for run in sorted((a.root / a.arm / name).glob("r*")):
            raw = [
                json.loads(x)
                for x in (run / "records.jsonl").read_text(encoding="utf-8").splitlines()
                if x.strip()
            ]
            for kind, comp in (("companion_on", True), ("companion_off", False)):
                d = work / name / run.name / kind
                d.mkdir(parents=True, exist_ok=True)
                with (d / "records.jsonl").open("w", encoding="utf-8") as f:
                    for rec in raw:
                        c, _, _ = api_record(rec, cfg["api"], store, companion=comp, attach=False)
                        f.write(json.dumps(c, ensure_ascii=False) + "\n")
                dirs[kind].append(d)
        for kind, ds in dirs.items():
            s = summarize(items, g, ds)
            out[f"{name}/{kind}"] = {
                k: round(s[k], 4)
                for k in ("answer_sem", "evidence", "composite", "composite_min_of_runs")
            }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
