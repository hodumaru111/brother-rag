"""평가 러너: 평가셋 전체를 같은 조건으로 실행하고 원본 로그를 남긴다.

    python -m brag.run --config configs/experiments/C_rerank.yaml --eval eval/dev_team.jsonl

출력: runs/<run_id>/records.jsonl, config.yaml(스냅샷), meta.json
실패·타임아웃도 지우지 않고 모두 기록한다.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime
from pathlib import Path

import yaml

from brag.config import load_config
from brag.io import read_jsonl
from brag.pipeline import build_pipeline
from brag.runtime import Deadline
from brag.schemas import EvalItem, PipelineResult, RunRecord, Status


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
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as f:
        for item in items:
            started = datetime.now()
            t0 = time.perf_counter()
            deadline = Deadline(timeout_s)
            ex = ThreadPoolExecutor(max_workers=1)
            fut = ex.submit(pipeline.answer, item.question, deadline)
            try:
                result = fut.result(timeout=timeout_s)
            except FutureTimeout:
                result = PipelineResult(
                    status=Status.TIMEOUT, error_stage="runner", error_message=f">{timeout_s}s"
                )
            except NotImplementedError as e:
                result = PipelineResult(
                    status=Status.RETRIEVAL_ERROR,
                    error_stage="not_implemented",
                    error_message=str(e),
                )
            except Exception as e:  # noqa: BLE001
                result = PipelineResult(
                    status=Status.GENERATION_ERROR,
                    error_stage="runner",
                    error_message=f"{type(e).__name__}: {e}",
                )
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
            latency = (time.perf_counter() - t0) * 1000
            if latency > timeout_s * 1000 and result.status != Status.TIMEOUT:
                result.status = Status.TIMEOUT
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
