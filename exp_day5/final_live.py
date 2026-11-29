"""Final integration evaluation: existing pipeline, API conversion, semantic grader.
Persistent per-question checkpoint; no qid-specific algorithm or Gold modification.

재개 안전성(P0-3): 문항 완료 = records·trace·api 세 파일 모두. 시작 시 `run_resume.reconcile_run` 이 대조해 api 변환 행만 없는
문항은 LLM 호출 없이 복구하고, 원자료가 모자라면 중단한다. config.json·contract.json 은 최초 한 번만 쓰고 재개 시 비교만 한다
(다르면 중단 — 새 설정은 새 --out 폴더). 채점 대상 답변은 운영 응답(resp.answer)이다(api_replay.api_record).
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
from exp_day5.llm_grade import GRADING_POLICY, SCHEMA_VERSION, Grader, prompt_sha256
from exp_day5.query_cache import embedding_meter
from exp_day5.run_lock import RunLockedError, run_lock
from exp_day5.run_resume import (
    ResumeError,
    append_row,
    asset_manifest,
    prepare_run_dir,
    reconcile_run,
    sha256_file,
)
from exp_day5.suff_audit import EvalIntegrityError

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
}


def rows(path):
    return (
        [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if path.exists()
        else []
    )


def append(path, value):
    append_row(path, value)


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


def convert_record(raw, cfg, pipe):
    """운영 서버와 같은 변환: 동반 근거는 설정(api.companion_footnotes)을 따른다(하드코딩 금지). 답변의 ESG 각주 덧붙임은
    파이프라인(optimization.footnote_attach)이 이미 답변에 넣었으므로 attach=False 가 운영 응답과 같다. LLM·임베딩 호출 없음."""
    converted, _, _ = api_record(
        raw,
        cfg["api"],
        pipe.store,
        companion=bool(cfg["api"].get("companion_footnotes", False)),
        attach=False,
    )
    return converted


def run_contract(cfg, set_name, git_sha, grader) -> dict:
    """재개 때 같아야 하는 평가 계약(평가셋·Gold 파일 해시, 색인, 채점 계약, git sha). config.json 과 별도로 contract.json 에 저장한다."""
    index_meta = Path(cfg["data"]["index_dir"]) / "index_meta.json"
    return {
        "set": set_name,
        "eval_set_sha256": sha256_file(Path(SETS[set_name])),
        "index_meta_sha256": sha256_file(index_meta) if index_meta.exists() else None,
        # 실제 청크·색인(벡터 배치 포함)·facts 파일 내용 해시 — 메타 파일만 같고 내용이 바뀐 경우를 계약 불일치로 잡는다
        "assets": asset_manifest(cfg),
        "grade_contract": {
            "schema": SCHEMA_VERSION,
            "policy": GRADING_POLICY,
            "prompt_sha256": prompt_sha256(),
            "judge_model": getattr(grader, "model", ""),
        },
        "git_sha": git_sha,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["screen", "full", "report"], required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--arm", choices=list(ARMS), default="v16")
    p.add_argument("--sample", type=int, default=6)
    p.add_argument(
        "--allow-git-change",
        action="store_true",
        help="재개 시 git sha 가 달라도 진행(코드 변경이 결과에 영향을 주지 않음을 사용자가 확인한 경우에만)",
    )
    p.add_argument(
        "--break-stale-lock",
        action="store_true",
        help="소유 프로세스가 같은 호스트에서 사라진 stale .run.lock 만 제거(다른 실행자가 살아 있으면 거부)",
    )
    a = p.parse_args()
    # 같은 --out 에 실행자는 한 명: records·trace·api·config·contract 를 두 실행자가 섞어 쓰지 못하게 한다(RunLockedError → 즉시 중단)
    with run_lock(a.out, break_stale=a.break_stale_lock):
        _main(a)


def _main(a):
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
            try:
                # 정식 평가: 계약(평가셋·Judge·자산 해시)이 같은 독립 회차만 집계한다. 계약 없는 구형 기록은 정식 점수로 발행하지 않는다
                report = summarize(
                    {r["qid"]: r for r in items}, graders[name], dirs, require_contract=True
                )
            except (
                EvalIntegrityError
            ) as e:  # 불완전·미채점·중복: 정식 점수를 발행하지 않는다(하네스는 계속)
                reports[f"{arm}/{name}"] = {"score_status": "NOT_ISSUED", "integrity_error": str(e)}
                print("INTEGRITY", arm, name, str(e), flush=True)
                return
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
            [(arm, "max30", sample(sets["max30"], a.sample), 1) for arm in ARMS]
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
            dest = a.out / arm / name / f"r{draw}"
            snapshot = deepcopy(cfg)
            snapshot["generation"]["prompt_version"] = pipe.prompt_version
            snapshot["optimization"]["selector"]["coverage"] = pipe.selector.coverage
            snapshot["optimization"]["subq"]["hint_enabled"] = variant.get("hint", False)
            contract = run_contract(cfg, name, sha, graders[name])
            state = prepare_run_dir(dest, snapshot, contract, allow_git_change=a.allow_git_change)
            fixed = reconcile_run(dest, lambda raw: convert_record(raw, cfg, pipe))
            if fixed["repaired_api"]:
                print("REPAIRED-API", arm, name, draw, fixed["repaired_api"], flush=True)
            done = set(fixed["done"])
            print("RUN", arm, name, draw, state, f"done={len(done)}", flush=True)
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
                # 비싼 LLM 결과(records·trace)를 먼저 저장하고 그 다음 변환 행을 추가한다. 변환 전에 끊기거나 변환이 실패해도
                # 다음 시작의 reconcile_run 이 저장된 기록만으로 api 행을 복구한다(LLM 재호출 없음).
                append(dest / "records.jsonl", raw)
                append(dest / "trace.jsonl", {"qid": item["qid"], **trace})
                append(dest / "api/records.jsonl", convert_record(raw, cfg, pipe))
                print("DONE", arm, name, draw, item["qid"], result.status, round(ms), flush=True)
            report(arm, name, items)
    for name, g in graders.items():
        print("JUDGE", name, g.cost, g.tokens, flush=True)


if __name__ == "__main__":
    try:
        main()
    except (ResumeError, RunLockedError) as e:
        raise SystemExit(f"재개 중단: {e}") from e
