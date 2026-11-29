# ruff: noqa: F811  (env 는 test_harness_resume_wire 에서 가져온 fixture)
"""#146 독립 검수 반영분이 실험 하네스(final_live 실험판)에서도 지켜지는지: 실행 잠금·계약 요구·자산 해시가 승인(plan_sha256)과 계약에 묶이는지. API 호출 0."""

from __future__ import annotations

import json
import threading

import pytest

from exp_day5.run_lock import LOCK_NAME, RunLockedError, run_lock
from exp_day5.run_resume import ResumeConfigMismatchError
from tests.test_experiment_harness import (  # noqa: F401
    FakePipe,
    approval_for,
    base_argv,
    dry_plan,
    env,
    execute,
    invoke,
)


def in_thread(fn):
    box = {}

    def run():
        try:
            box["ok"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["err"] = e

    t = threading.Thread(target=run)
    t.start()
    t.join(timeout=60)
    return box


def test_execute_is_refused_while_another_runner_holds_the_out_directory_but_dry_run_still_works(
    env,
):
    argv = base_argv(env)
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "ap.json")
    holding, release = threading.Event(), threading.Event()

    def holder():
        with run_lock(env.out):
            holding.set()
            release.wait(timeout=30)

    h = threading.Thread(target=holder)
    h.start()
    assert holding.wait(timeout=10)
    try:
        box = in_thread(lambda: invoke(env, argv + ["--execute", "--approval", str(ap)]))
        assert isinstance(box.get("err"), RunLockedError)  # 기록·원장을 섞지 않도록 즉시 중단
        assert not list(env.out.glob("*/*/r*")) and not (env.out / "budget_ledger.jsonl").exists()
        assert in_thread(lambda: dry_plan(env, argv)).get(
            "ok"
        )  # dry-run 은 계획 파일만 쓰므로 잠그지 않는다
        rbox = in_thread(lambda: invoke(env, ["--phase", "report", "--out", str(env.out)]))
        assert isinstance(rbox.get("err"), RunLockedError)  # report 도 요약을 쓰므로 잠근다
    finally:
        release.set()
        h.join()
    assert not (env.out / LOCK_NAME).exists()


def test_lock_is_released_after_execute_and_after_a_budget_abort(env):
    execute(env, base_argv(env))
    assert not (env.out / LOCK_NAME).exists()
    execute(env, base_argv(env))  # 재개
    assert not (env.out / LOCK_NAME).exists()


def test_report_and_compare_issue_no_formal_score_for_runs_without_a_contract_unless_historical(
    env, capsys
):
    execute(env, base_argv(env, "--arms", "v16", "cx"))
    for arm in ("v16", "cx"):  # 구형 실행처럼 계약 파일을 없앤다(기록은 그대로)
        (env.out / arm / "max30" / "r1" / "contract.json").unlink()
    capsys.readouterr()
    invoke(env, ["--phase", "report", "--out", str(env.out)])
    out = capsys.readouterr().out
    summary = json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))
    assert "INTEGRITY" in out and all(v["score_status"] == "NOT_ISSUED" for v in summary.values())
    assert all("contract.json" in v["integrity_error"] for v in summary.values())
    invoke(
        env, ["--phase", "report", "--out", str(env.out), "--legacy-cache"]
    )  # 명시적 역사적 재현
    hist = json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))
    assert {v["score_status"] for v in hist.values()} == {
        "HISTORICAL_REPLAY_NO_CONTRACT"
    }  # 신규 strict 와 구분
    assert {v["contract_status"] for v in hist.values()} == {"ABSENT"}


def test_report_verifies_the_contract_of_new_runs(env):
    execute(env, base_argv(env, "--draws", "2"))
    invoke(env, ["--phase", "report", "--out", str(env.out)])
    s = json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))["v16/max30"]
    assert s["score_status"] == "COMPLETE_STRICT" and s["contract_status"] == "VERIFIED"
    # r2 의 계약만 바꾸면(같은 config.json) 독립 반복으로 인정하지 않는다
    c2 = env.out / "v16" / "max30" / "r2" / "contract.json"
    c = json.loads(c2.read_text(encoding="utf-8"))
    c["eval_set_sha256"] = "f" * 64
    c2.write_text(json.dumps(c), encoding="utf-8")
    invoke(env, ["--phase", "report", "--out", str(env.out)])
    bad = json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))["v16/max30"]
    assert bad["score_status"] == "NOT_ISSUED" and "평가 계약이 다르다" in bad["integrity_error"]


def add_vector(env, text="[[0.1,0.2]]"):
    f = env.tmp / "idx" / "vector_batch_0000.json"
    f.write_text(text, encoding="utf-8")
    return f


def test_plan_hash_and_contract_bind_to_the_actual_index_content(env):
    argv = base_argv(env)
    vec = add_vector(env)
    plan1 = dry_plan(env, argv)
    pf = plan1["preflight"]["v16"]
    assert (
        pf["index_files"] == 2 and len(pf["assets_manifest_sha256"]) == 64
    )  # index_meta + 벡터 배치(자산 매니페스트 재사용)
    ap = approval_for(plan1, env.tmp / "ap.json")
    invoke(env, argv + ["--execute", "--approval", str(ap)])
    con = json.loads(
        (env.out / "v16" / "max30" / "r1" / "contract.json").read_text(encoding="utf-8")
    )
    assert set(con["assets"]["index"]) == {
        "index_meta.json",
        "vector_batch_0000.json",
    }  # 실행 계약에도 같은 해시
    vec.write_text(
        "[[0.9,0.2]]", encoding="utf-8"
    )  # 같은 경로·같은 메타·같은 길이, 벡터 내용만 변경
    plan2 = dry_plan(env, argv)
    assert plan2["preflight"]["v16"]["assets_manifest_sha256"] != pf["assets_manifest_sha256"]
    assert (
        plan2["plan_sha256"] != plan1["plan_sha256"]
    )  # 승인(plan_sha256)이 실제 데이터 내용에 묶인다
    with pytest.raises(SystemExit, match="plan_sha256"):  # 옛 승인은 새 데이터에 쓸 수 없다
        invoke(env, argv + ["--execute", "--approval", str(ap)])
    ap2 = approval_for(plan2, env.tmp / "ap2.json")
    with pytest.raises(SystemExit, match="다른 실험 계획"):  # 같은 --out 도 계획 수준에서 막힌다
        invoke(env, argv + ["--execute", "--approval", str(ap2)])
    (env.out / "plan.json").unlink()  # 계획 파일이 없는 폴더라도 run 수준 계약이 막는다
    with pytest.raises(ResumeConfigMismatchError, match="assets"):
        invoke(env, argv + ["--execute", "--approval", str(ap2)])
