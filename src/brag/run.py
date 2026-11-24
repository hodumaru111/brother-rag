"""평가 러너: 평가셋 전체를 같은 조건으로 실행하고 원본 로그를 남긴다.

    python -m brag.run --config configs/experiments/C_rerank.yaml --eval eval/dev_team.jsonl

출력: runs/<run_id>/records.jsonl, config.yaml(스냅샷), meta.json, (optimization.trace 이면) trace.jsonl
실패·타임아웃도 지우지 않고 모두 기록한다.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path

import yaml

from brag.config import load_config
from brag.io import read_jsonl
from brag.pipeline import answer_with_timeout, build_pipeline
from brag.schemas import EvalItem, RunRecord


def git_sha() -> str:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=7", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        dirty = subprocess.call(["git", "diff", "--quiet"]) != 0
        return sha + ("-dirty" if dirty else "")
    except Exception:  # noqa: BLE001
        return "nogit"


def run(config_path: str, eval_path: str, out_dir: str = "runs", limit: int | None = None) -> Path:
    cfg = load_config(config_path)
    items = [EvalItem.model_validate(r) for r in read_jsonl(eval_path)]
    if limit:
        items = items[:limit]
    sha = git_sha()
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}_{cfg['name']}_{sha.split('-')[0]}"
    run_dir = Path(out_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), "utf-8")
    meta = {
        "run_id": run_id,
        "config": config_path,
        "eval": eval_path,
        "git_sha": sha,
        "n_items": len(items),
        "started_at": datetime.now().isoformat(),
    }

    pipeline = build_pipeline(cfg)
    timeout_s = float(cfg.get("timeout_s", 60))
    # optimization.trace: 추가 LLM 단계의 후보·선택(chunk_id 만)을 trace.jsonl 로 남긴다 (스키마 밖 실험 진단)
    trace_on = bool((cfg.get("optimization") or {}).get("trace"))
    trace_f = (run_dir / "trace.jsonl").open("w", encoding="utf-8") if trace_on else None
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as f:
        for item in items:
            started = datetime.now()
            trace: dict | None = {} if trace_on else None
            result, latency = answer_with_timeout(pipeline, item.question, timeout_s, trace)
            if trace_f is not None:
                trace_f.write(json.dumps({"qid": item.qid, **trace}, ensure_ascii=False) + "\n")
                trace_f.flush()
            rec = RunRecord(
                **result.model_dump(),
                run_id=run_id,
                qid=item.qid,
                config_name=cfg["name"],
                git_sha=sha,
                started_at=started,
                latency_ms=round(latency, 1),
                retries=sum(1 for c in result.llm_calls if c.attempt > 0),
            )
            f.write(rec.model_dump_json() + "\n")
            f.flush()
            print(f"[{item.qid}] {rec.status} {rec.latency_ms:.0f}ms")

    if trace_f is not None:
        trace_f.close()
    meta["finished_at"] = datetime.now().isoformat()
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    print(f"→ {run_dir}")
    return run_dir


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True)
    p.add_argument("--eval", required=True)
    p.add_argument("--out", default="runs")
    p.add_argument("--limit", type=int)
    a = p.parse_args()
    run(a.config, a.eval, a.out, a.limit)


if __name__ == "__main__":
    main()
