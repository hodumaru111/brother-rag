# ruff: noqa: F811  (env 는 test_harness_resume_wire 에서 가져온 fixture — 인자로 다시 받는 것이 pytest 규칙)
"""실험 하네스(final_live) 통합 시험: dry-run·승인 게이트·다중 구성·예산 중단/재개·시간 제한 방식·report/compare. 가짜 파이프라인만 — API 0.

#146 의 P0 시험(test_harness_resume_wire.py)과 같은 fixture(FakePipe·MiniGrader·env)를 재사용한다.
"""

from __future__ import annotations

import copy
import json
import socket
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from brag.schemas import PipelineResult, Stage, Status
from exp_day5 import final_live
from exp_day5.run_resume import read_rows
from tests.test_harness_resume_wire import (  # noqa: F401  (env 는 fixture)
    API_CFG,
    MODEL,
    FakePipe,
    MiniGrader,
    approval_for,
    env,
    hit,
)

SHA = "a" * 40


class FakeBackend:
    def __init__(self):
        self.calls = 0

    def complete(self, **kw):
        self.calls += 1
        return SimpleNamespace(input_tokens=100, output_tokens=10, text="ok", model="gen-x")


class LLMPipe(FakePipe):
    """문항마다 chat 호출을 n 번 한다(가드가 세는 백엔드 경유)."""

    def __init__(self, cfg, n_calls=3, **kw):
        super().__init__(cfg, **kw)
        self.n_calls = n_calls
        self.llm = SimpleNamespace(backend=FakeBackend())

    def answer(self, question, deadline, trace=None):
        for _ in range(self.n_calls):
            self.llm.backend.complete(model="gen-x", system=None, user="x" * 50, max_tokens=20)
        return super().answer(question, deadline, trace)


class SlowPipe(FakePipe):
    def answer(self, question, deadline, trace=None):
        time.sleep(0.3)
        return super().answer(question, deadline, trace)


def invoke(env, argv, pipe=None, *, grader=None, builds=None, meter=None):
    pipe = pipe or FakePipe(env.cfg)

    def build(cfg):
        if builds is not None:
            builds.append(1)
        return pipe

    with (
        patch.object(final_live, "SETS", {"max30": str(env.ev)}),
        patch.object(final_live, "load_dotenv"),
        patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
        patch.object(final_live, "build_pipeline", side_effect=build),
        patch.object(final_live, "Grader", return_value=grader or env.grader),
        patch.object(
            final_live, "embedding_meter", side_effect=meter or (lambda cfg, ledger: nullcontext())
        ),
        patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
        patch.object(socket.socket, "connect", side_effect=AssertionError("네트워크 호출 금지")),
    ):
        final_live.main(argv)


def dry_plan(env, argv):
    invoke(env, argv)
    return json.loads((env.out / "plan.dry-run.json").read_text(encoding="utf-8"))


def execute(env, argv, pipe=None, *, scale=10, **kw):
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "approval.json", scale=scale)
    invoke(env, argv + ["--execute", "--approval", str(ap)], pipe, **kw)


def base_argv(env, *extra):
    return ["--phase", "full", "--out", str(env.out), "--draws", "1", *extra]


# ───────────── dry-run: 호출 0, 실행 흔적 0 ─────────────
def test_dry_run_calls_nothing_builds_nothing_and_writes_only_the_plan(env, capsys):
    def forbidden(*a, **k):
        raise AssertionError("dry-run 에서 호출·생성 금지")

    with (
        patch.object(final_live, "SETS", {"max30": str(env.ev)}),
        patch.object(final_live, "load_dotenv", side_effect=forbidden),  # 키(.env)도 읽지 않는다
        patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
        patch.object(final_live, "build_pipeline", side_effect=forbidden),
        patch.object(final_live, "Grader", side_effect=forbidden),
        patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
    ):
        final_live.main(
            ["--phase", "full", "--arms", "v16", "cx", "--out", str(env.out), "--draws", "2"]
        )
    out = capsys.readouterr().out
    assert "[dry-run] 유료 호출 0" in out and "합계" in out and "PREFLIGHT v16 READY" in out
    assert sorted(p.name for p in env.out.iterdir()) == ["plan.dry-run.json"]
    plan = json.loads((env.out / "plan.dry-run.json").read_text(encoding="utf-8"))
    assert plan["mode"] == "dry-run" and len(plan["entries"]) == 4  # 2 arm × 2 draw
    assert plan["estimate"]["totals"]["questions"] == 8 and plan["arms"]["cx"]["pipe"] == {
        "prompt": "v16_cx"
    }
    assert (
        plan["arms"]["cx"]["vs"] == "v16" and plan["plan_sha256"] == plan["estimate"]["plan_sha256"]
    )


def test_dry_run_does_not_clobber_an_existing_real_plan(env):
    execute(env, base_argv(env))
    real = (env.out / "plan.json").read_bytes()
    invoke(env, base_argv(env))
    assert (env.out / "plan.json").read_bytes() == real  # dry-run 은 plan.dry-run.json 에만 쓴다


def test_list_arms_needs_no_out_dir_and_prints_the_library(capsys, env):
    with patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()):
        final_live.main(["--list-arms"])  # 실제 YAML 로 E-03 사다리까지 만든다
    out = capsys.readouterr().out
    assert "e03_f_rerank" in out and "e03_r_verify" in out and "e04_kp" in out and "cxall" in out
    assert not env.out.exists()


# ───────────── 승인 게이트 ─────────────
def run_dirs(env):
    return [p for p in env.out.glob("*/*/r*")] if env.out.exists() else []


def test_execute_without_approval_is_refused_before_anything_is_built(env):
    def forbidden(cfg):
        raise AssertionError("승인 전에 파이프라인을 만들면 안 된다")

    with pytest.raises(SystemExit, match="승인 기록 파일이 없음"):
        with (
            patch.object(final_live, "SETS", {"max30": str(env.ev)}),
            patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
            patch.object(final_live, "build_pipeline", side_effect=forbidden),
            patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
        ):
            final_live.main(base_argv(env, "--execute"))
    assert run_dirs(env) == [] and not (env.out / "plan.json").exists()


def test_approval_for_another_plan_or_too_small_caps_is_refused(env):
    plan = dry_plan(env, base_argv(env))
    other = approval_for(plan | {"plan_sha256": "0" * 64}, env.tmp / "other.json")
    with pytest.raises(SystemExit, match="plan_sha256"):
        invoke(env, base_argv(env, "--execute", "--approval", str(other)))
    small = approval_for(plan, env.tmp / "small.json", scale=1, extra=-1)
    with pytest.raises(SystemExit, match="계획 최대"):
        invoke(env, base_argv(env, "--execute", "--approval", str(small)))
    assert run_dirs(env) == []


def test_preflight_missing_data_blocks_execution_even_with_valid_approval(env):
    (env.tmp / "idx" / "index_meta.json").unlink()
    plan = dry_plan(env, base_argv(env))
    assert plan["preflight"]["v16"]["status"] == "MISSING"
    ap = approval_for(plan, env.tmp / "ap.json")
    with pytest.raises(SystemExit, match="MISSING 색인 메타"):
        invoke(env, base_argv(env, "--execute", "--approval", str(ap)))
    assert run_dirs(env) == []


def test_unknown_arm_is_rejected(env):
    with pytest.raises(SystemExit, match="알 수 없는 arm"):
        invoke(env, base_argv(env, "--arms", "nope"))


def test_v7_page_arm_is_blocked_by_missing_asset_and_declares_brochure_exclusion(env):
    from exp_day5 import experiment_plan as ep

    gone = {
        "data.chunks": str(env.tmp / "no" / "chunks.jsonl"),
        "data.index_dir": str(env.tmp / "no" / "index"),
    }
    with patch.dict(
        ep.V7_PAGE, gone
    ):  # 이 PC 에 V7 원본 자산이 있어도 시험은 '없는 경우'를 고정한다
        plan = dry_plan(env, base_argv(env, "--arms", "e03_v7_page"))
        pf = plan["preflight"]["e03_v7_page"]
        assert pf["status"] == "MISSING" and "v7-page-data" in plan["arms"]["e03_v7_page"]["needs"]
        ap = approval_for(plan, env.tmp / "ap.json")
        with pytest.raises(SystemExit, match="MISSING"):
            invoke(env, base_argv(env, "--arms", "e03_v7_page", "--execute", "--approval", str(ap)))
    assert run_dirs(env) == []


def test_out_dir_started_with_another_plan_is_refused(env):
    execute(env, base_argv(env))
    with pytest.raises(SystemExit, match="다른 실험 계획"):
        execute(env, base_argv(env, "--arms", "cx"))


# ───────────── 다중 구성(arm) ─────────────
def test_multi_arm_run_isolates_arm_state_and_shares_the_pipeline(env):
    builds = []
    pipe = FakePipe(env.cfg)
    execute(env, base_argv(env, "--arms", "cx", "kp", "v16"), pipe, builds=builds)
    assert len(builds) == 1  # 해석된 설정이 같은 arm 은 파이프라인을 공유
    snaps = {
        a: json.loads((env.out / a / "max30" / "r1" / "config.json").read_text(encoding="utf-8"))
        for a in ("cx", "kp", "v16")
    }
    assert (
        snaps["cx"]["generation"]["prompt_version"] == "v16_cx"
        and snaps["cx"]["generation"]["keep_partial_answer"] is False
    )
    assert (
        snaps["kp"]["generation"]["keep_partial_answer"] is True
        and snaps["kp"]["generation"]["prompt_version"] == "v16"
    )
    assert (
        snaps["v16"]["generation"]["prompt_version"] == "v16"
        and snaps["v16"]["generation"]["keep_partial_answer"] is False
    )  # 앞 arm 상태가 새지 않는다
    for a in ("cx", "kp", "v16"):  # arm 별 독립 결과(records·trace·api·config·contract)
        d = env.out / a / "max30" / "r1"
        assert [
            len(read_rows(d / f)) for f in ("records.jsonl", "trace.jsonl", "api/records.jsonl")
        ] == [2, 2, 2]
        assert json.loads((d / "contract.json").read_text(encoding="utf-8"))["arm"] == a
    assert (env.out / "experiment_report.md").exists()
    rep = (env.out / "experiment_report.md").read_text(encoding="utf-8")
    assert "COMPLETE_STRICT" in rep and "prompt v16→v16_cx" in rep  # 무엇이 바뀌었는지 표기


def test_each_arm_run_ids_are_distinct_so_repeats_stay_independent(env):
    execute(env, base_argv(env, "--arms", "v16", "cx", "--draws", "2"))
    ids = {
        r["run_id"]
        for a in ("v16", "cx")
        for d in (1, 2)
        for r in read_rows(env.out / a / "max30" / f"r{d}" / "records.jsonl")
    }
    assert ids == {"v16-max30-r1", "v16-max30-r2", "cx-max30-r1", "cx-max30-r2"}


def test_screen_phase_uses_screen_sets_sample(env):
    argv = ["--phase", "screen", "--arms", "v16", "--screen-sets", "max30:1", "--out", str(env.out)]
    execute(env, argv)
    assert len(read_rows(env.out / "v16" / "max30" / "r1" / "records.jsonl")) == 1


# ───────────── 예산 중단·재개·정지 파일 ─────────────
def test_budget_abort_discards_the_interrupted_question_keeps_usage_and_resumes_cumulatively(
    env, capsys
):
    argv = base_argv(env, "--draws", "2")
    plan = dry_plan(env, argv)
    tot = plan["estimate"]["totals"]
    tight = approval_for(
        plan, env.tmp / "tight.json", scale=1
    )  # 상한 = 계획 최대(문항당 chat 2회 가정)
    assert tight.exists() and tot["chat_calls_max"] == 8
    pipe = LLMPipe(env.cfg, n_calls=3)  # 실제로는 문항당 3회 — 추정을 넘는다
    with pytest.raises(SystemExit) as ei:
        invoke(env, argv + ["--execute", "--approval", str(tight)], pipe)
    assert ei.value.code == 3 and "BUDGET-ABORT" in capsys.readouterr().out
    r1, r2 = env.out / "v16" / "max30" / "r1", env.out / "v16" / "max30" / "r2"
    assert len(read_rows(r1 / "records.jsonl")) == 2  # 완료된 문항은 보존
    assert (
        not (r2 / "records.jsonl").exists() or read_rows(r2 / "records.jsonl") == []
    )  # 중단된 문항은 기록하지 않는다(오류 문항으로 오염 금지)
    st = json.loads((env.out / "budget_state.json").read_text(encoding="utf-8"))
    assert (
        st["aborted"]
        and "소진" in st["aborted"]
        and st["calls"]["chat"] == 8
        and st["cost_usd"] > 0
    )
    ev = [
        json.loads(x)["event"]
        for x in (env.out / "budget_ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert ev.count("start") == 8 and ev.count("end") == 8  # 호출 8건(= 상한), 호출마다 start→end
    # 상한을 올린 승인(같은 계획 해시)으로 재개 → 남은 문항만 하고 사용량은 누적된다
    roomy = approval_for(plan, env.tmp / "roomy.json", scale=10)
    pipe2 = LLMPipe(env.cfg, n_calls=3)
    invoke(env, argv + ["--execute", "--approval", str(roomy)], pipe2)
    assert len(pipe2.calls) == 2 and pipe2.llm.backend.calls == 6  # r2 의 2문항만 새로 호출
    assert [len(read_rows(d / "api/records.jsonl")) for d in (r1, r2)] == [2, 2]
    st2 = json.loads((env.out / "budget_state.json").read_text(encoding="utf-8"))
    assert st2["calls"]["chat"] == 8 + 6 and st2["aborted"] is None


def test_stop_file_prevents_any_call_and_records_nothing(env):
    argv = base_argv(env)
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "ap.json")
    env.out.joinpath("STOP.flag").write_text("stop", encoding="utf-8")
    pipe = LLMPipe(env.cfg)
    with pytest.raises(SystemExit) as ei:
        invoke(env, argv + ["--execute", "--approval", str(ap)], pipe)
    assert ei.value.code == 3 and pipe.llm.backend.calls == 0
    assert (
        not (env.out / "v16" / "max30" / "r1" / "records.jsonl").exists()
        or read_rows(env.out / "v16" / "max30" / "r1" / "records.jsonl") == []
    )


def test_budget_state_written_even_for_a_clean_run(env):
    execute(env, base_argv(env), LLMPipe(env.cfg, n_calls=2))
    st = json.loads((env.out / "budget_state.json").read_text(encoding="utf-8"))
    assert (
        st["calls"]["chat"] == 4
        and st["aborted"] is None
        and "공급자가 강제하는 지출 한도가 아님" in st["note"]
    )


# ───────────── 시간 제한 방식 (D-08) ─────────────
def test_server_timeout_mode_matches_production_rule_and_records_timeout(env):
    env.cfg["api"] = {**API_CFG, "server_timeout_s": 0.05}
    execute(env, base_argv(env, "--timeout-mode", "server"), SlowPipe(env.cfg))
    d = env.out / "v16" / "max30" / "r1"
    recs = read_rows(d / "records.jsonl")
    assert {r["status"] for r in recs} == {"timeout"} and all(r["latency_ms"] >= 50 for r in recs)
    h = read_rows(d / "trace.jsonl")[0]["harness"]
    assert (h["timeout_mode"], h["timeout_s"], h["usage_complete"]) == ("server", 0.05, False)
    assert (
        h["settled"] is True and h["scope"] == "v16/max30/r1/q1"
    )  # 작업 스레드가 끝나기를 기다려 확정(drain)
    assert json.loads((d / "contract.json").read_text(encoding="utf-8"))["timeout_mode"] == "server"
    api = read_rows(d / "api/records.jsonl")
    assert all(r["abstained"] for r in api)  # 운영과 같이 시간 초과 = 거부 응답


def test_harness60_mode_keeps_the_old_direct_call_and_is_part_of_the_contract(env):
    env.cfg["api"] = {**API_CFG, "server_timeout_s": 0.05}
    execute(env, base_argv(env, "--timeout-mode", "harness60"), SlowPipe(env.cfg))
    d = env.out / "v16" / "max30" / "r1"
    assert {r["status"] for r in read_rows(d / "records.jsonl")} == {"answered"}  # 60초 한도라 통과
    assert read_rows(d / "trace.jsonl")[0]["harness"]["timeout_mode"] == "harness60"
    with pytest.raises(
        SystemExit, match="다른 실험 계획"
    ):  # 방식이 다르면 다른 계획(재개·승인 재사용 불가)
        execute(env, base_argv(env, "--timeout-mode", "server"), FakePipe(env.cfg))


# ───────────── report / compare ─────────────
def test_report_phase_with_all_cached_makes_no_judge_calls_and_writes_report(env, capsys):
    execute(env, base_argv(env, "--arms", "v16", "cx"))
    invoke(env, ["--phase", "report", "--out", str(env.out)])
    out = capsys.readouterr().out
    assert "캐시 Miss(=새 채점 계약 호출 필요) 0건" in out
    summary = json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))
    assert set(summary) == {"v16/max30", "cx/max30"} and all(
        v["score_status"] == "COMPLETE_STRICT" for v in summary.values()
    )
    assert "report 리포트" in (env.out / "experiment_report.md").read_text(encoding="utf-8")


class MissGrader(MiniGrader):
    def cached(self, item, answer):
        return None  # 새 계약으로는 한 번도 채점하지 않은 답변


def test_report_with_cache_misses_is_refused_in_dry_run_and_writes_the_judge_plan(env, capsys):
    execute(env, base_argv(env))
    mg = MissGrader()
    with pytest.raises(SystemExit) as ei:
        invoke(env, ["--phase", "report", "--out", str(env.out)], grader=mg)
    out = capsys.readouterr().out
    assert (
        ei.value.code == 2 and "채점 호출 2건 필요" in out and not mg.seen
    )  # 채점기는 호출되지 않았다
    jp = json.loads((env.out / "judge_plan.dry-run.json").read_text(encoding="utf-8"))
    assert jp["totals"]["judge_calls_max"] == 2 * 2 * 2 and jp["work"][0]["misses"] == 2
    assert not (env.out / "report_summary.json").exists()


def test_report_with_cache_misses_runs_only_with_a_plan_bound_approval(env):
    execute(env, base_argv(env))
    jp = None
    with pytest.raises(SystemExit):
        invoke(env, ["--phase", "report", "--out", str(env.out)], grader=MissGrader())
    jp = json.loads((env.out / "judge_plan.dry-run.json").read_text(encoding="utf-8"))
    with pytest.raises(SystemExit, match="승인 미충족"):
        invoke(env, ["--phase", "report", "--out", str(env.out), "--execute"], grader=MissGrader())
    ap = approval_for(
        {"plan_sha256": jp["plan_sha256"], "estimate": {"totals": jp["totals"]}},
        env.tmp / "jap.json",
    )
    invoke(
        env,
        ["--phase", "report", "--out", str(env.out), "--execute", "--approval", str(ap)],
        grader=MissGrader(),
    )
    assert (env.out / "report_summary.json").exists()


def test_compare_phase_scores_screen_arm_against_the_baseline_on_the_same_questions(env, capsys):
    base_out = env.tmp / "base_out"
    base_env = SimpleNamespace(**{**vars(env), "out": base_out})
    execute(base_env, ["--phase", "full", "--out", str(base_out), "--draws", "2"])
    execute(
        env,
        ["--phase", "screen", "--arms", "cx", "--screen-sets", "max30:1", "--out", str(env.out)],
    )
    capsys.readouterr()
    invoke(
        env, ["--phase", "compare", "--arms", "cx", "--base", str(base_out), "--out", str(env.out)]
    )
    out = capsys.readouterr().out
    cmp_ = json.loads((env.out / "compare_summary.json").read_text(encoding="utf-8"))
    assert set(cmp_) == {"max30/base/cx", "max30/cx"}
    assert (
        cmp_["max30/base/cx"]["n"] == cmp_["max30/cx"]["n"] == 1
    )  # 기준선도 같은 1문항 부분집합만 집계
    assert cmp_["max30/base/cx"]["runs"] == 2 and "[COMPLETE_STRICT]" in out
    assert (env.out / "experiment_report.md").exists()


def test_legacy_cache_flag_is_forwarded_and_marks_replay(env):
    seen = {}

    def fake_grader(*a, **kw):
        seen.update(kw)
        return env.grader

    with (
        patch.object(final_live, "Grader", side_effect=fake_grader),
        patch.object(final_live, "SETS", {"max30": str(env.ev)}),
        patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
        patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
    ):
        final_live.main(["--phase", "report", "--out", str(env.out), "--legacy-cache"])
    assert (
        seen["legacy_ok"] is True and seen["offline"] is True
    )  # 사전 계산은 offline 채점기(키·호출 불필요)


_ = (PipelineResult, Stage, Status, hit, MODEL)


def test_embedding_path_production_skips_the_meter_and_is_part_of_the_contract(env):
    entered = []

    class Meter:
        def __enter__(self):
            entered.append(1)

        def __exit__(self, *a):
            return False

    argv = base_argv(env, "--embedding-path", "production")
    plan = dry_plan(env, argv)
    ap = approval_for(plan, env.tmp / "ap.json")
    with patch.object(final_live, "embedding_meter", return_value=Meter()):
        # invoke() 가 embedding_meter 를 nullcontext 로 덮으므로 여기서는 직접 패치 순서를 바꿔 호출한다
        with (
            patch.object(final_live, "SETS", {"max30": str(env.ev)}),
            patch.object(final_live, "load_dotenv"),
            patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
            patch.object(final_live, "build_pipeline", return_value=FakePipe(env.cfg)),
            patch.object(final_live, "Grader", return_value=env.grader),
            patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
            patch.object(
                socket.socket, "connect", side_effect=AssertionError("네트워크 호출 금지")
            ),
        ):
            final_live.main(argv + ["--execute", "--approval", str(ap)])
    assert entered == []  # production 경로에서는 하네스 계량기(쿼리 벡터 캐시)를 쓰지 않는다
    d = env.out / "v16" / "max30" / "r1"
    assert (
        json.loads((d / "contract.json").read_text(encoding="utf-8"))["embedding_path"]
        == "production"
    )
    assert plan["contract"]["embedding_path"] == "production"
