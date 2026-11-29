"""Final integration evaluation: existing pipeline, API conversion, semantic grader.
Persistent per-question checkpoint; no qid-specific algorithm or Gold modification.

재개 안전성(P0-3): 문항 완료 = records·trace·api 세 파일 모두. 시작 시 `run_resume.reconcile_run` 이 대조해 api 변환 행만 없는
문항은 LLM 호출 없이 복구하고, 원자료가 모자라면 중단한다. config.json·contract.json 은 최초 한 번만 쓰고 재개 시 비교만 한다
(다르면 중단 — 새 설정은 새 --out 폴더). 채점 대상 답변은 운영 응답(resp.answer)이다(api_replay.api_record).

실험 하네스(E-03·E-04 준비): `--arms`(구성 선택)·`--screen-sets`(소표본)·`compare`(기준선 비교)·arm 라이브러리(`experiment_plan.ARMS`
= 기존 v16/v17/coverage/subq_hint + CX 4종 + native + E-03 사다리 + E-04 정책 암). 기존 구현(`exp/A-day5-final-cx`·`-v16min` 의
`--arms/--screen-sets/compare`)을 이식하되 #146 의 새 채점 캐시 계약·strict 집계·재개·응답 기준 채점 위에서 동작한다.

**유료 호출 안전장치(기본 dry-run)**: 계획·사전 점검·호출 수/비용 추정만 하고 아무 것도 호출하지 않는다. 실제 실행은
`--execute --approval <승인 JSON>` 이 있어야 하며, 승인은 계획 해시(plan_sha256)에 묶이고 호출 수·비용 상한이 실행 중 강제된다
(`budget_guard`: 기존 V7 회귀 도구의 Budget·승인 스키마 v2 이식). 상한 초과·정지 파일·429·사용량 불명이면 그 문항을 기록하지 않고 중단한다.

    python -m exp_day5.final_live --phase full --arms e03_v7_d1 e03_lean_d1 --out .cache/e03/s1            # dry-run: 계획·추정
    python -m exp_day5.final_live --phase full --arms ... --out ... --execute --approval approval.json      # 승인 후 실행
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import threading
import time
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from brag.app.convert import usage_is_complete
from brag.config import load_config
from brag.pipeline import build_pipeline
from brag.runtime import Deadline
from brag.schemas import EvalItem, RunRecord, Status
from exp_day5 import experiment_cli as xc
from exp_day5 import experiment_plan as ep
from exp_day5.api_replay import api_record
from exp_day5.budget_guard import (
    BudgetAbort,
    canonical_sha256,
    install_backend_budget,
    install_embedding_guard,
)
from exp_day5.final_table import summarize
from exp_day5.llm_grade import Grader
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
from exp_day5.scope_ctx import scope_context
from exp_day5.suff_audit import EvalIntegrityError
from exp_day5.usage_scope import (
    DRAIN_DEFAULT_S,
    ScopedLedger,
    UnsettledTimeout,
    drain,
    read_ledger,
    reconcile_usage,
    run_scoped,
    usage_for_record,
)

SETS = {
    "max30": "C:/dev/brag-a-day5-prtr/eval/day5_dev_v3_review2.jsonl",
    "dev30": "eval/dev_team.jsonl",
    "c": "docs/DAY5_MAX30C_HELDOUT.jsonl",
}
BASE_CONFIG = "configs/final_preparation/bge_v16.yaml"
# 기본 screen 구성(기존 하네스와 동일). 그 밖의 arm 은 --arms 로 고른다
DEFAULT_SCREEN_ARMS = ("v16", "v17", "coverage", "subq_hint")
# 하위 호환: 이전 하네스의 ARMS(이름 → 파이프라인 속성). 정본은 experiment_plan 의 arm 라이브러리다
ARMS = {n: dict(a.pipe) for n, a in ep.LEGACY.items()}
PIPE_ATTR = {"prompt": "prompt_version", "partial": "keep_partial_answer", "order": "context_order"}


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


def run_contract(
    cfg, set_name, git_sha, grader, *, arm="", timeout_mode="server", embedding_path="meter"
) -> dict:
    """재개 때 같아야 하는 평가 계약(평가셋·Gold 파일 해시, 색인, 채점 계약, 시간 제한 방식, git sha). config.json 과 별도로 contract.json 에 저장한다."""
    index_meta = Path(cfg["data"]["index_dir"]) / "index_meta.json"
    return {
        "set": set_name,
        "arm": arm,
        "eval_set_sha256": sha256_file(Path(SETS[set_name])),
        "index_meta_sha256": sha256_file(index_meta) if index_meta.exists() else None,
        # 실제 청크·색인(벡터 배치 포함)·facts 파일 내용 해시 — 메타 파일만 같고 내용이 바뀐 경우를 계약 불일치로 잡는다
        "assets": asset_manifest(cfg),
        "grade_contract": xc.grade_contract(getattr(grader, "model", "")),
        "timeout_mode": timeout_mode,
        "embedding_path": embedding_path,
        "git_sha": git_sha,
    }


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["screen", "full", "report", "compare"])
    p.add_argument("--out", type=Path)
    p.add_argument("--arm", default="v16", help="full 단계 단일 구성(--arms 가 없을 때)")
    p.add_argument(
        "--arms", nargs="+", help="screen/full/compare 대상 구성. 이름 목록은 --list-arms 로 본다"
    )
    p.add_argument("--list-arms", action="store_true", help="arm 라이브러리를 출력하고 종료")
    p.add_argument("--sample", type=int, default=6)
    p.add_argument(
        "--screen-sets",
        help="screen 대상 '평가셋:문항수,...' 예) max30:12,dev30:6 (기본 max30:--sample)",
    )
    p.add_argument("--sets", nargs="+", help="대상 평가셋 이름(기본: 전부)")
    p.add_argument("--draws", type=int, help="full 단계 회차 수(기본: max30 2, 나머지 1)")
    p.add_argument("--base", type=Path, help="compare 기준선 출력 폴더(full 단계 결과, v16 r1·r2)")
    p.add_argument(
        "--allow-git-change",
        action="store_true",
        help="재개 시 git sha 가 달라도 진행(코드 변경이 결과에 영향을 주지 않음을 사용자가 확인한 경우에만)",
    )
    p.add_argument(
        "--timeout-mode",
        choices=["server", "harness60"],
        default="server",
        help="server=운영과 같은 answer_with_timeout(api.server_timeout_s, 기본 45초) / harness60=예전 Deadline(timeout_s) 직접 호출(D-08)",
    )
    p.add_argument(
        "--break-stale-lock",
        action="store_true",
        help="소유 프로세스가 같은 호스트에서 사라진 stale .run.lock 만 제거(다른 실행자가 살아 있으면 거부)",
    )
    p.add_argument(
        "--no-brochure",
        action="store_true",
        help="브로슈어 근거 문항을 모든 arm 에서 제외(쪽 단위 V7 데이터와 짝지은 비교용)",
    )
    p.add_argument(
        "--extra-set",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="평가셋 추가(예: no_ev36=.cache/e04/no_ev36.jsonl). --sets 로 고를 수 있다",
    )
    p.add_argument(
        "--drain-s",
        type=float,
        default=DRAIN_DEFAULT_S,
        help="시간 초과 뒤 취소할 수 없는 작업 스레드가 끝나기를 기다리는 제한(초). 넘기면 실행을 안전하게 중단(exit 4)",
    )
    p.add_argument(
        "--embedding-path",
        choices=["meter", "production"],
        default="meter",
        help="meter=하네스 계량 경로(쿼리 벡터 파일 캐시·max_retries=0·원장; 호출 비용 절감) / production=운영 경로(SDK 기본 재시도, 계량·캐시 없음; 예산 가드는 호출 수를 센다)",
    )
    p.add_argument(
        "--asset-root",
        action="append",
        default=[],
        help="cwd 에 없는 데이터·색인·facts 를 찾을 폴더(반복 가능)",
    )
    p.add_argument(
        "--legacy-cache",
        action="store_true",
        help="옛 형식 채점 캐시를 읽는다(역사적 재현 전용; 결과에 HISTORICAL 표시, 비교 불가)",
    )
    p.add_argument(
        "--execute", action="store_true", help="실제 실행(기본은 dry-run). --approval 필수"
    )
    p.add_argument("--approval", type=Path, help="유료 호출 승인 JSON(plan_sha256 에 묶임)")
    a = p.parse_args(argv)
    if not a.list_arms and (a.phase is None or a.out is None):
        p.error("--phase 와 --out 이 필요하다(--list-arms 제외)")
    return a


def print_library(library):
    for n, a in sorted(library.items()):
        print(f"{n:22}{a.group:13}vs={a.vs or '-':16} {'; '.join(a.changes)}")


def main(argv=None):
    a = parse_args(argv)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip()
    base_cfg = load_config(BASE_CONFIG)
    library = ep.load_arm_library(lambda path: load_config(path))
    if a.list_arms:
        print_library(library)
        return
    for spec in a.extra_set:
        name, _, path = spec.partition("=")
        if not name or not path:
            raise SystemExit(f"--extra-set 형식 오류: {spec!r} (NAME=PATH)")
        SETS[name] = path
    set_names = a.sets or list(SETS)
    if not a.out:  # --list-arms 외에는 parse_args 가 막는다
        return
    sets = {k: rows(Path(SETS[k])) for k in set_names}
    a.out.mkdir(parents=True, exist_ok=True)
    asset_roots = [Path(r) for r in a.asset_root]
    # 같은 --out 에 실행자는 한 명: 기록·원장·요약을 쓰는 실행(--execute, report, compare)은 잠금을 잡는다. dry-run 은 plan.dry-run.json 만 쓰므로 잠그지 않는다
    guard = (
        run_lock(a.out, break_stale=a.break_stale_lock)
        if (a.execute or a.phase in ("report", "compare"))
        else nullcontext()
    )
    with guard:
        if a.phase in ("screen", "full"):
            return run_phase(a, sha, base_cfg, library, sets, asset_roots)
        return report_phase(a, sha, base_cfg, library, sets, asset_roots)


# ───────────────────────────── screen/full ─────────────────────────────
def run_phase(a, sha, base_cfg, library, sets, asset_roots):
    arm_names = a.arms or (list(DEFAULT_SCREEN_ARMS) if a.phase == "screen" else [a.arm])
    setup = xc.build_setup(
        arm_names=arm_names,
        library=library,
        loader=lambda path: load_config(path),
        rows_by_set=sets,
        sets_paths=SETS,
        phase=a.phase,
        screen_sets=a.screen_sets or f"max30:{a.sample}",
        draws=a.draws,
        sample=sample,
        out_dir=a.out,
        asset_roots=asset_roots,
        judge_model=str(base_cfg["generation"].get("model", "")),
        timeout_mode=a.timeout_mode,
        embedding_path=a.embedding_path,
        no_brochure=a.no_brochure,
    )
    print(ep.summarize_plan_table(setup.estimate), flush=True)
    for n, r in setup.preflight.items():
        print("PREFLIGHT", n, r["status"], *r["problems"], flush=True)
    if not a.execute:
        path = xc.write_plan(a.out, setup, mode="dry-run", name="plan.dry-run.json")
        print(f"[dry-run] 유료 호출 0. 계획·추정: {path}  plan_sha256={setup.plan_sha}", flush=True)
        return
    approval = xc.require_approval(a.approval, setup)
    existing = a.out / "plan.json"
    if (
        existing.exists()
        and json.loads(existing.read_text(encoding="utf-8"))["plan_sha256"] != setup.plan_sha
    ):
        raise SystemExit(
            f"{existing}: 이 --out 폴더는 다른 실험 계획으로 시작됐다 — 새 폴더를 쓰세요"
        )
    xc.write_plan(a.out, setup, mode="execute")
    env = Path("C:/dev/brother-rag.env")
    load_dotenv(env if env.exists() else "C:/dev/brother-rag/.env", override=False)
    budget = xc.make_budget(approval, base_cfg, a.out)
    restore_emb = _install_embedding_guard(budget)
    try:
        _execute(a, sha, setup, budget, sets)
    except BudgetAbort as e:
        budget.persist()
        print("BUDGET-ABORT", e, flush=True)
        raise SystemExit(3) from e
    except UnsettledTimeout as e:
        budget.persist()
        print("UNSETTLED-TIMEOUT", e, flush=True)
        raise SystemExit(4) from e
    finally:
        budget.persist()
        restore_emb()
        _write_usage_reconciliation(a.out, budget)
        print("USAGE", json.dumps(budget.snapshot(), ensure_ascii=False), flush=True)


def _write_usage_reconciliation(out: Path, budget) -> dict:
    """비용 원장 ↔ 문항별 사용량 대조를 usage_reconciliation.json 으로 남긴다(중단돼도 finally 에서 쓴다)."""
    rec = reconcile_usage(read_ledger(budget.ledger_path), budget.snapshot())
    Path(out, "usage_reconciliation.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return rec


def _install_embedding_guard(budget):
    try:
        return install_embedding_guard(budget)
    except ImportError:  # openai 미설치(시험 환경) — 임베딩 호출 자체가 없다
        return lambda: None


def make_graders(a, set_names, budget, *, offline=False):
    graders = {}
    judge_lock = threading.Lock()
    for name in set_names:
        digest = hashlib.sha256(Path(SETS[name]).read_bytes()).hexdigest()
        g = Grader(
            "configs/base.yaml",
            a.out / f"grade_cache_{digest}.jsonl",
            workers=4,
            legacy_ok=a.legacy_cache,
            offline=offline,
        )
        if budget is not None and hasattr(getattr(g.client, "backend", None), "complete"):
            install_backend_budget(g.client, budget, kind="judge")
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
    return graders


def _execute(a, sha, setup, budget, sets):
    graders = make_graders(a, list(sets), budget)
    reports = {}
    summary_name = f"{a.phase}_summary.json"

    def report(arm, name, items):
        dirs = [
            x / "api"
            for x in sorted((a.out / arm / name).glob("r*"))
            if (x / "api/records.jsonl").exists()
        ]
        if not dirs:
            return
        try:
            r = summarize(
                {i["qid"]: i for i in items},
                graders[name],
                dirs,
                ignore_unexpected=False,
                historical_replay=a.legacy_cache,
                require_contract=True,  # 정식 평가: 계약이 같은 독립 회차만. 계약 없는 구형 기록은 --legacy-cache(역사적 재현)로만
            )
        except (
            EvalIntegrityError
        ) as e:  # 불완전·미채점·중복: 정식 점수를 발행하지 않는다(하네스는 계속)
            reports[f"{arm}/{name}"] = {"score_status": "NOT_ISSUED", "integrity_error": str(e)}
            print("INTEGRITY", arm, name, str(e), flush=True)
            return
        reports[f"{arm}/{name}"] = r
        (a.out / summary_name).write_text(
            json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            "SUMMARY",
            arm,
            name,
            json.dumps(
                {k: v for k, v in r.items() if k not in ("per_q", "rows", "per_question")},
                ensure_ascii=True,
            ),
            flush=True,
        )

    pipes = {}  # 해석된 설정이 같은 arm 은 파이프라인(리랭커 모델 로드 등)을 공유한다
    defaults = {}
    ledger = ScopedLedger()  # 임베딩 계량기 원장 — 문항 scope 별로 나눠 담는다(타임아웃 뒤 늦은 호출이 다음 문항에 섞이지 않게)
    warned = False
    typical_cost = float(setup.estimate["totals"]["cost_usd_typical"])
    first_cfg = next(iter(setup.arm_cfgs.values()))
    first_cfg["_index_dimension"] = json.loads(
        (Path(first_cfg["data"]["index_dir"]) / "index_meta.json").read_text()
    )["dimension"]
    with embedding_meter(first_cfg, ledger) if a.embedding_path == "meter" else nullcontext():
        for e in setup.entries:
            arm = setup.arms[e.arm]
            cfg = setup.arm_cfgs[e.arm]
            meta = Path(cfg["data"]["index_dir"]) / "index_meta.json"
            cfg["_index_dimension"] = (
                json.loads(meta.read_text())["dimension"]
                if meta.exists()
                else first_cfg["_index_dimension"]
            )
            key = canonical_sha256(cfg)
            if key not in pipes:
                pipes[key] = build_pipeline(cfg)
                llm = getattr(pipes[key], "llm", None)
                if hasattr(getattr(llm, "backend", None), "complete"):
                    install_backend_budget(llm, budget, kind="chat")
                defaults[key] = _capture_defaults(pipes[key], cfg)
            pipe = pipes[key]
            eff = _apply_arm(pipe, arm, defaults[key])
            items = [setup.items_by_set[e.set][q] for q in e.qids]
            dest = a.out / e.arm / e.set / f"r{e.draw}"
            snapshot = deepcopy(cfg)
            snapshot.setdefault("generation", {})["prompt_version"] = eff["prompt_version"]
            snapshot.setdefault("generation", {})["keep_partial_answer"] = eff[
                "keep_partial_answer"
            ]
            opt = snapshot.setdefault("optimization", {})
            opt.setdefault("selector", {})["coverage"] = eff["coverage"]
            opt.setdefault("subq", {})["hint_enabled"] = eff["hint"]
            opt["context_order"] = eff["context_order"]
            contract = run_contract(
                cfg,
                e.set,
                sha,
                graders[e.set],
                arm=e.arm,
                timeout_mode=a.timeout_mode,
                embedding_path=a.embedding_path,
            )
            state = prepare_run_dir(dest, snapshot, contract, allow_git_change=a.allow_git_change)
            fixed = reconcile_run(dest, lambda raw, c=cfg, p=pipe: convert_record(raw, c, p))
            if fixed["repaired_api"]:
                print("REPAIRED-API", e.arm, e.set, e.draw, fixed["repaired_api"], flush=True)
            done = set(fixed["done"])
            print("RUN", e.arm, e.set, e.draw, state, f"done={len(done)}", flush=True)
            server_timeout = float(cfg.get("api", {}).get("server_timeout_s", 45))
            for item in items:
                if item["qid"] in done:
                    continue
                EvalItem.model_validate(item)
                scope = f"{e.arm}/{e.set}/r{e.draw}/{item['qid']}"
                trace = {}
                started = datetime.now()
                fut = None
                if a.timeout_mode == "server":
                    # 운영 서버와 같은 한도·스레드 규칙(answer_with_timeout 과 같은 상태·예외 매핑). 작업 스레드에 문항 scope 를 건다
                    result, ms, fut = run_scoped(
                        pipe, item["question"], server_timeout, trace, scope
                    )
                    timeout_s = server_timeout
                else:
                    t0 = time.perf_counter()
                    with scope_context(scope):
                        result = pipe.answer(item["question"], Deadline(cfg["timeout_s"]), trace)
                    ms = (time.perf_counter() - t0) * 1000
                    timeout_s = cfg["timeout_s"]
                    if ms > timeout_s * 1000:
                        result.status = Status.TIMEOUT
                # 기록의 호출 목록은 '결과를 받은(또는 시간 초과로 포기한) 시점'에 닫는다 — 이후 늦은 호출은 이 기록이 아니라 late·원장에만 남는다
                result.llm_calls += ledger.close(scope)
                # 시간 초과: 작업 스레드는 취소할 수 없다. 끝나기를 제한 시간 기다려(settled) 늦은 호출·비용을 원장에 확정한다.
                settled = True
                if result.status == Status.TIMEOUT and fut is not None:
                    settled = drain(fut, a.drain_s)
                record = RunRecord(
                    **result.model_dump(),
                    run_id=f"{e.arm}-{e.set}-r{e.draw}",
                    qid=item["qid"],
                    config_name=e.arm,
                    git_sha=sha,
                    started_at=started,
                    latency_ms=ms,
                    retries=sum(c.attempt > 0 for c in result.llm_calls),
                )
                record = RunRecord(
                    **result.model_dump(),
                    run_id=f"{e.arm}-{e.set}-r{e.draw}",
                    qid=item["qid"],
                    config_name=e.arm,
                    git_sha=sha,
                    started_at=started,
                    latency_ms=ms,
                    retries=sum(c.attempt > 0 for c in result.llm_calls),
                )
                raw = record.model_dump(mode="json")
                observed = usage_for_record(read_ledger(budget.ledger_path), scope)
                # 사용량 상태: 원장에 완결된 호출만 있고(settled·UNKNOWN 0·실패 0) 호출 기록이 유실되지 않았을 때만 KNOWN. 아니면 관측된 하한(추정하지 않음)
                known = settled and observed["complete"] and observed["failed_calls"] == 0
                harness = {
                    "timeout_mode": a.timeout_mode,
                    "timeout_s": timeout_s,
                    "usage_complete": usage_is_complete(result),
                    "scope": scope,
                    "settled": settled,
                    "usage_status": "KNOWN_FROM_LEDGER" if known else "UNKNOWN_LOWER_BOUND",
                    "usage_observed": observed,
                }
                # 비싼 LLM 결과(records·trace)를 먼저 저장하고 그 다음 변환 행을 추가한다. 변환 전에 끊기거나 변환이 실패해도
                # 다음 시작의 reconcile_run 이 저장된 기록만으로 api 행을 복구한다(LLM 재호출 없음).
                append(dest / "records.jsonl", raw)
                append(dest / "trace.jsonl", {"qid": item["qid"], "harness": harness, **trace})
                append(dest / "api/records.jsonl", convert_record(raw, cfg, pipe))
                print(
                    "DONE", e.arm, e.set, e.draw, item["qid"], result.status, round(ms), flush=True
                )
                if not warned and typical_cost and budget.cost > 1.5 * typical_cost:
                    warned = True  # 실제 비용이 사전 추정(전형)을 넘기 시작했다 — 중단은 승인 상한이 한다. 알리기만 한다
                    print(
                        f"COST-WARN 누적 ${budget.cost:.4f} > 사전 전형 추정 ${typical_cost:.4f} × 1.5 — 승인 상한(${budget.max_cost})에서 중단된다",
                        flush=True,
                    )
                if not settled:
                    raise UnsettledTimeout(
                        f"{scope}: 시간 초과 작업이 {a.drain_s}s 안에 끝나지 않았다(취소 불가) — 늦은 호출·비용이 확정되지 않아 실행을 중단한다. "
                        "이 문항은 TIMEOUT 으로 기록됐고 사용량은 UNKNOWN_LOWER_BOUND 다. 같은 --out 으로 재개하면 다음 문항부터 이어간다"
                    )
            report(e.arm, e.set, items)
    for name, g in graders.items():
        print("JUDGE", name, g.cost, g.tokens, flush=True)
    xc.write_report_md(a.out, reports, setup, budget.snapshot())


def _capture_defaults(pipe, cfg):
    sel = getattr(pipe, "selector", None)
    return {
        "prompt_version": getattr(
            pipe, "prompt_version", cfg.get("generation", {}).get("prompt_version", "v16")
        ),
        "keep_partial_answer": bool(getattr(pipe, "keep_partial_answer", False)),
        "context_order": str(getattr(pipe, "context_order", "") or ""),
        "coverage": bool(getattr(sel, "coverage", False)) if sel is not None else False,
        "hint": bool(
            pipe.cfg.get("optimization", {}).get("subq", {}).get("hint_enabled", False)
            if isinstance(getattr(pipe, "cfg", None), dict)
            else False
        ),
    }


def _apply_arm(pipe, arm, defaults):
    """arm 의 런타임 속성을 적용한다. 지정하지 않은 속성은 그 파이프라인이 설정에서 가진 기본값으로 되돌려, arm 간 상태가 새지 않게 한다."""
    p = arm.pipe
    eff = {
        "prompt_version": p.get("prompt", defaults["prompt_version"]),
        "keep_partial_answer": bool(p.get("partial", defaults["keep_partial_answer"])),
        "context_order": str(p.get("order", defaults["context_order"]) or ""),
        "coverage": bool(p.get("coverage", defaults["coverage"])),
        "hint": bool(p.get("hint", defaults["hint"])),
    }
    pipe.prompt_version = eff["prompt_version"]
    pipe.keep_partial_answer = eff["keep_partial_answer"]
    pipe.context_order = eff["context_order"]
    if getattr(pipe, "selector", None) is not None:
        pipe.selector.coverage = eff["coverage"]
    if isinstance(getattr(pipe, "cfg", None), dict):
        pipe.cfg.setdefault("optimization", {}).setdefault("subq", {})["hint_enabled"] = eff["hint"]
    return eff


# ───────────────────────────── report / compare ─────────────────────────────
def _arm_dirs(out: Path, arm: str, name: str):
    return [
        x / "api"
        for x in sorted((out / arm / name).glob("r*"))
        if (x / "api/records.jsonl").exists()
    ]


def report_phase(a, sha, base_cfg, library, sets, asset_roots):
    """report: out 아래 모든 arm 의 저장된 실행 요약. compare: --arms 의 r1 을 --base 기준선(같은 문항)과 비교.
    새 채점 계약으로 채점한 적 없는 답변이 있으면(캐시 Miss) 채점 호출이 필요하므로 --execute --approval 이 있어야 한다. 생성·임베딩 호출은 없다."""
    arms = a.arms or [x.name for x in sorted(a.out.iterdir()) if x.is_dir() and x.name in library]
    work = []  # (label, set, 대상 items, dirs)
    for arm in arms:
        for name, items in sets.items():
            d1 = _arm_dirs(a.out, arm, name)
            if not d1:
                continue
            if a.phase == "report":
                work.append((f"{arm}/{name}", name, {i["qid"]: i for i in items}, d1, False))
                continue
            r1 = a.out / arm / name / "r1" / "api"
            if not (r1 / "records.jsonl").exists():
                continue
            qids = {
                json.loads(x)["qid"]
                for x in (r1 / "records.jsonl").read_text("utf-8").splitlines()
                if x.strip()
            }
            sub = {i["qid"]: i for i in items if i["qid"] in qids}
            base_dirs = _arm_dirs(a.base, "v16", name) if a.base else []
            if base_dirs:
                work.append((f"{name}/base/{arm}", name, sub, base_dirs, True))
            work.append((f"{name}/{arm}", name, sub, [r1], True))
    # 채점 캐시 Miss 사전 계산(호출 없음)
    graders = make_graders(a, list(sets), None, offline=True)
    need = 0
    desc = []
    for label, name, items, dirs, _subset in work:
        recs = {}
        for d in dirs:
            for line in (d / "records.jsonl").read_text("utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    recs[(str(d), r["qid"])] = r
        seen = miss = 0
        for d in dirs:
            drecs = {q: r for (dd, q), r in recs.items() if dd == str(d)}
            s, m = ep.judge_cache_misses(items, drecs, graders[name])
            seen += s
            miss += m
        need += miss
        desc.append(
            {
                "label": label,
                "set": name,
                "dirs": [str(d) for d in dirs],
                "judgeable": seen,
                "misses": miss,
            }
        )
    print(
        f"채점 대상 {sum(d['judgeable'] for d in desc)}건 중 캐시 Miss(=새 채점 계약 호출 필요) {need}건",
        flush=True,
    )
    for d in desc:
        print("  ", d["label"], "judgeable", d["judgeable"], "miss", d["misses"], flush=True)
    if a.legacy_cache:
        print(
            "[legacy-cache] 옛 캐시 재사용 허용 — 결과는 HISTORICAL_REPLAY 이며 새 strict 점수·타 arm 과 비교 불가",
            flush=True,
        )
    budget = None
    if need:
        retries = int(base_cfg.get("max_retries", 1))
        plan = {
            "plan_sha256": canonical_sha256({"phase": a.phase, "work": desc, "base": str(a.base)}),
            "totals": {
                "chat_calls_max": 0,
                "embedding_calls_max": 0,
                "judge_calls_max": need * 2 * (retries + 1),
                "cost_usd_assumed_max": round(
                    need * 2 * (retries + 1) * ep.JUDGE_PROFILE["cost_per_call"], 4
                ),
            },
        }
        (
            a.out / "judge_plan.dry-run.json" if not a.execute else a.out / "judge_plan.json"
        ).write_text(
            json.dumps({"work": desc, **plan}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not a.execute:
            print(
                f"[dry-run] 채점 호출 {need}건 필요 — 호출하지 않았다. plan_sha256={plan['plan_sha256']}",
                flush=True,
            )
            raise SystemExit(2)
        from exp_day5.budget_guard import load_approval

        approval, probs = load_approval(a.approval, plan)
        if probs:
            raise SystemExit("실행 거부(채점 호출 승인 미충족):\n - " + "\n - ".join(probs))
        env = Path("C:/dev/brother-rag.env")
        load_dotenv(env if env.exists() else "C:/dev/brother-rag/.env", override=False)
        budget = xc.make_budget(approval, base_cfg, a.out)
        graders = make_graders(a, list(sets), budget)
    out = {}
    try:
        for label, name, items, dirs, subset in work:
            try:
                s = summarize(
                    items,
                    graders[name],
                    dirs,
                    ignore_unexpected=subset or a.phase == "compare",
                    historical_replay=a.legacy_cache,
                    require_contract=True,
                )
            except EvalIntegrityError as e:
                out[label] = {"score_status": "NOT_ISSUED", "integrity_error": str(e)}
                print("INTEGRITY", label, e, flush=True)
                continue
            out[label] = s
            t = s["tokens_per_q"]
            print(
                f"{label:34} [{s['score_status']}] n={s['n']:2} A={s['answer_sem']:.3f} E={_f(s['evidence'])} C={_f(s['composite'], 1)} "
                f"unj={s['unjust_refusal_per_run']:.1f} norm={s['normal_refusal_per_run']:.1f} false={s['false_answer_per_run']:.1f} "
                f"tok={t['total']:.0f} p95={s['p95_latency_s']:.1f}",
                flush=True,
            )
    except BudgetAbort as e:
        print("BUDGET-ABORT", e, flush=True)
        if budget is not None:
            budget.persist()
        raise SystemExit(3) from e
    finally:
        if budget is not None:
            budget.persist()
    name = "compare_summary.json" if a.phase == "compare" else "report_summary.json"
    (a.out / name).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    xc.write_report_md(
        a.out,
        out,
        None,
        budget.snapshot() if budget is not None else None,
        title=f"{a.phase} 리포트",
    )


def _f(v, nd=3):
    return "-" if v is None else f"{v:.{nd}f}"


if __name__ == "__main__":
    try:
        main()
    except (ResumeError, RunLockedError) as e:
        raise SystemExit(f"재개 중단: {e}") from e
