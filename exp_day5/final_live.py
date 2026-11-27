"""Final integration evaluation: existing pipeline, API conversion, semantic grader.
Persistent per-question checkpoint; no qid-specific algorithm or Gold modification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import threading
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from brag.config import load_config
from brag.pipeline import build_pipeline
from brag.runtime import Deadline
from brag.schemas import EvalItem, RunRecord, Status
from exp_day5.api_replay import api_record
from exp_day5.final_table import summarize
from exp_day5.llm_grade import Grader
from exp_day5.query_cache import embedding_meter

SETS = {
    "max30": "C:/dev/brag-a-day5-prtr/eval/day5_dev_v3_review2.jsonl",
    "dev30": "eval/dev_team.jsonl",
    "c": "docs/DAY5_MAX30C_HELDOUT.jsonl",
}
ARMS = {
    "v16": {},
    "v17": {"prompt": "v17_subq_safe"},
    "coverage": {"coverage": True},
    "subq_hint": {"hint": True},
    # CX(#142) 정책 이식 후보(기존 v16 기준선과 개별·결합 효과 비교)
    "cx": {"prompt": "v16_cx"},
    "kp": {"partial": True},
    "fl": {"order": "first_last"},
    "cxall": {"prompt": "v16_cx", "partial": True, "order": "first_last"},
}


def rows(path):
    return (
        [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if path.exists()
        else []
    )


def append(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False) + "\n")


def sample(items, n):
    groups = {}
    for item in items:
        groups.setdefault(item["category"], []).append(item)
    for group in groups.values():
        group.sort(key=lambda r: hashlib.sha256(r["question"].encode()).hexdigest())
    out = []
    while len(out) < n:
        advanced = False
        for key in sorted(groups):
            if groups[key] and len(out) < n:
                out.append(groups[key].pop(0))
                advanced = True
        if not advanced:
            break
    return out


def compare(a, sets, graders):
    """screen 결과(arm 별 r1)를 같은 문항의 기준선(--base 의 v16 r1·r2, 이미 채점·저장된 기록)과 비교한다. 생성 호출 0, 신규 답변 채점만."""
    import statistics

    arms = a.arms or [x.name for x in sorted(a.out.iterdir()) if x.is_dir() and x.name in ARMS]
    out = {}
    for arm in arms:
        for name, items in sets.items():
            d = a.out / arm / name / "r1" / "api"
            if not (d / "records.jsonl").exists():
                continue
            qids = {
                json.loads(x)["qid"]
                for x in (d / "records.jsonl").read_text("utf-8").splitlines()
                if x.strip()
            }
            sub = {r["qid"]: r for r in items if r["qid"] in qids}
            base_dirs = [
                b / "api"
                for b in sorted((a.base / "v16" / name).glob("r*"))
                if (b / "api/records.jsonl").exists()
            ]
            for label, dirs in (("base", base_dirs), (arm, [d])):
                s = summarize(sub, graders[name], dirs)
                out[f"{name}/{label}/{arm}"] = {
                    k: s[k]
                    for k in (
                        "runs",
                        "n",
                        "answer_sem",
                        "evidence",
                        "composite",
                        "composite_min_of_runs",
                        "unjust_refusal_per_run",
                        "normal_refusal_per_run",
                        "false_answer_per_run",
                        "p95_latency_s",
                    )
                } | {"tok_q": s["tokens_per_q"]["total"]}
                t = out[f"{name}/{label}/{arm}"]
                print(
                    f"{name:6}{label:>6} vs {arm:6} n={t['n']:2} A={t['answer_sem']:.3f} E={t['evidence']:.3f} "
                    f"C={t['composite']:.1f} unj={t['unjust_refusal_per_run']:.1f} norm={t['normal_refusal_per_run']:.1f} "
                    f"false={t['false_answer_per_run']:.1f} tok={t['tok_q']:.0f} p95={t['p95_latency_s']:.1f}",
                    flush=True,
                )
    (a.out / "compare_summary.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _ = statistics


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["screen", "full", "report", "compare"], required=True)
    p.add_argument(
        "--arms", nargs="+", choices=list(ARMS), help="screen/compare 대상 구성(기본: 전부)"
    )
    p.add_argument(
        "--screen-sets",
        default="max30",
        help="screen 대상 '평가셋:문항수,...' 예) max30:12,dev30:6",
    )
    p.add_argument("--base", type=Path, help="compare 기준선 출력 폴더(full 단계 결과, v16 r1·r2)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--arm", choices=list(ARMS), default="v16")
    p.add_argument("--sample", type=int, default=6)
    a = p.parse_args()
    env = Path("C:/dev/brother-rag.env")
    load_dotenv(env if env.exists() else "C:/dev/brother-rag/.env", override=False)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip()
    cfg = load_config("configs/final_preparation/bge_v16.yaml")
    cfg["_index_dimension"] = json.loads(
        (Path(cfg["data"]["index_dir"]) / "index_meta.json").read_text()
    )["dimension"]
    a.out.mkdir(parents=True, exist_ok=True)
    sets = {k: rows(Path(v)) for k, v in SETS.items()}
    graders = {}
    judge_lock = threading.Lock()
    for name, _items in sets.items():
        digest = hashlib.sha256(Path(SETS[name]).read_bytes()).hexdigest()
        g = Grader("configs/base.yaml", a.out / f"grade_cache_{digest}.jsonl", workers=4)
        original = g.client.complete

        def metered(*args, _original=original, _set=name, **kw):
            text, calls = _original(*args, **kw)
            with judge_lock:
                for call in calls:
                    append(
                        a.out / "judge_calls.jsonl", {"set": _set, **call.model_dump(mode="json")}
                    )
            return text, calls

        g.client.complete = metered
        graders[name] = g
    reports = {}

    def report(arm, name, items):
        dirs = [
            x / "api"
            for x in sorted((a.out / arm / name).glob("r*"))
            if (x / "api/records.jsonl").exists()
        ]
        if dirs:
            report = summarize({r["qid"]: r for r in items}, graders[name], dirs)
            reports[f"{arm}/{name}"] = report
            (a.out / f"{a.phase}_summary.json").write_text(
                json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(
                "SUMMARY",
                arm,
                name,
                json.dumps(
                    {k: v for k, v in report.items() if k not in ("per_q", "rows", "per_question")},
                    ensure_ascii=True,
                ),
                flush=True,
            )

    if a.phase == "compare":
        compare(a, sets, graders)
        return
    if a.phase == "report":
        for arm in ARMS:
            for name, items in sets.items():
                report(arm, name, items)
        return
    pipe = None
    ledger = []
    with embedding_meter(cfg, ledger):
        pipe = build_pipeline(cfg)
        plan = (
            [
                (arm, name, sample(sets[name], int(n)), 1)
                for arm in (a.arms or list(ARMS))
                for name, n in (x.split(":") for x in a.screen_sets.split(","))
            ]
            if a.phase == "screen"
            else [
                (a.arm, name, items, draw)
                for name, items in sets.items()
                for draw in range(1, 3 if name == "max30" else 2)
            ]
        )
        for arm, name, items, draw in plan:
            variant = ARMS[arm]
            pipe.prompt_version = variant.get("prompt", "v16")
            pipe.selector.coverage = variant.get("coverage", False)
            pipe.cfg["optimization"]["subq"]["hint_enabled"] = variant.get("hint", False)
            pipe.keep_partial_answer = variant.get("partial", False)
            pipe.context_order = variant.get("order", "")
            dest = a.out / arm / name / f"r{draw}"
            dest.mkdir(parents=True, exist_ok=True)
            snapshot = deepcopy(cfg)
            snapshot["generation"]["prompt_version"] = pipe.prompt_version
            snapshot["optimization"]["selector"]["coverage"] = pipe.selector.coverage
            snapshot["optimization"]["subq"]["hint_enabled"] = variant.get("hint", False)
            snapshot["generation"]["keep_partial_answer"] = pipe.keep_partial_answer
            snapshot["optimization"]["context_order"] = pipe.context_order
            (dest / "config.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            done = {r["qid"] for r in rows(dest / "records.jsonl")}
            for item in items:
                if item["qid"] in done:
                    continue
                EvalItem.model_validate(item)
                ledger.clear()
                trace = {}
                started = datetime.now()
                t0 = time.perf_counter()
                result = pipe.answer(item["question"], Deadline(cfg["timeout_s"]), trace)
                ms = (time.perf_counter() - t0) * 1000
                if ms > cfg["timeout_s"] * 1000:
                    result.status = Status.TIMEOUT
                result.llm_calls += list(ledger)
                record = RunRecord(
                    **result.model_dump(),
                    run_id=f"{arm}-{name}-r{draw}",
                    qid=item["qid"],
                    config_name=arm,
                    git_sha=sha,
                    started_at=started,
                    latency_ms=ms,
                    retries=sum(c.attempt > 0 for c in result.llm_calls),
                )
                raw = record.model_dump(mode="json")
                append(dest / "records.jsonl", raw)
                append(dest / "trace.jsonl", {"qid": item["qid"], **trace})
                converted, _, _ = api_record(
                    raw, cfg["api"], pipe.store, companion=True, attach=False
                )
                append(dest / "api/records.jsonl", converted)
                print("DONE", arm, name, draw, item["qid"], result.status, round(ms), flush=True)
            report(arm, name, items)
    for name, g in graders.items():
        print("JUDGE", name, g.cost, g.tokens, flush=True)


if __name__ == "__main__":
    main()
