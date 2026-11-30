# ruff: noqa: F811  (pytest fixture 를 import 해 인자로 쓰는 관용 패턴)
import json

import pytest
from lab_helpers import fake_repo, no_network  # noqa: F401

from brag.evaluate.lab.cli import main


def runs(fake_repo):
    return fake_repo / "runs" / "evaluation_lab"


def test_run_status_export_resume_flow(fake_repo, capsys):
    assert main(["run", "--mode", "quick", "--run-id", "c1", "--stop-after", "7"]) == 0
    assert main(["status", "--run-id", "c1"]) == 0
    assert main(["resume", "--run-id", "c1"]) == 0
    assert main(["export", "--run-id", "c1"]) == 0
    assert '"executed": 30' in capsys.readouterr().out
    assert (
        runs(fake_repo) / "c1" / "state.sqlite"
    ).exists()  # 저장 위치는 worktree 의 runs/evaluation_lab


def test_status_reports_counts_activity_and_export_state(fake_repo, capsys):
    main(["run", "--run-id", "c2", "--stop-after", "5"])
    capsys.readouterr()
    assert main(["status", "--run-id", "c2"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["executed"] == 5 and d["not_run"] == 25 and d["status"] == "stopped_early"
    assert d["process_active"] is False and d["export"]["state"] == "complete"


def test_export_verify_flag(fake_repo, capsys):
    main(["run", "--run-id", "cv", "--stop-after", "3"])
    capsys.readouterr()
    assert main(["export", "--run-id", "cv", "--verify"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "complete"
    (runs(fake_repo) / "cv" / "grades.jsonl").write_text("x\n", encoding="utf-8")
    assert main(["export", "--run-id", "cv", "--verify"]) == 1


@pytest.mark.parametrize(
    "args",
    [
        ["run", "--mode", "custom", "--questions", "29"],
        ["run", "--mode", "custom", "--questions", "101"],
        ["run", "--mode", "regression"],
        ["run", "--mode", "weakness"],
        ["run", "--repeat", "2"],
        ["run", "--repeat", "0"],
        ["run", "--seed", "-1"],
        ["run", "--adapter", "brother"],
        ["run", "--mode", "quick", "--questions", "40"],
        ["run", "--run-id", "../evil"],
        ["run", "--run-id", "NUL"],
        ["run", "--run-id", "aux.txt"],
        ["run", "--run-id", "bad."],
        ["run", "--token-budget", "0"],
        ["run", "--max-retries", "2"],
        ["run", "--stop-after", "0"],
        ["run", "--mock-wrong", "101"],
        ["run", "--mock-wrong", "-1"],
        ["run", "--mock-wrong", "60", "--mock-partial", "60"],
    ],
)
def test_invalid_args_exit_code_2(fake_repo, args, capsys):
    assert main(args) == 2
    assert "설정 오류" in capsys.readouterr().err
    assert not (runs(fake_repo)).exists() or not any(
        runs(fake_repo).iterdir()
    )  # 아무것도 만들지 않음


@pytest.mark.parametrize(
    "args",
    [
        ["run", "--repeat", "True"],
        ["run", "--repeat", "3.0"],
        ["run", "--seed", "nan"],
        ["run", "--seed", "inf"],
        ["run", "--questions", "30.5"],
        ["run", "--mode", "bogus"],
        ["run", "--difficulty", "상"],
        ["run", "--out-root", "C:\\x"],
    ],
)
def test_malformed_cli_text_is_rejected_by_parser(fake_repo, args):
    with pytest.raises(SystemExit) as e:
        main(args)
    assert e.value.code == 2


def test_custom_and_options(fake_repo):
    rc = main(["run", "--mode", "custom", "--questions", "45", "--difficulty", "mixed", "--repeat", "3",
               "--seed", "42", "--run-id", "c3"])  # fmt: skip
    assert rc == 0
    m = json.loads((runs(fake_repo) / "c3" / "run_manifest.json").read_text(encoding="utf-8"))
    assert m["planned_questions"] == 135 and m["seed"] == 42 and len(m["rounds"]) == 3


def test_unknown_run_and_integrity_codes(fake_repo, capsys):
    assert main(["status", "--run-id", "nope"]) == 2
    assert main(["resume", "--run-id", "nope"]) == 2
    main(["run", "--run-id", "c4", "--stop-after", "3"])
    g = runs(fake_repo) / "c4" / "gold.jsonl"
    g.write_text(g.read_text(encoding="utf-8").replace("단위", "변조", 1), encoding="utf-8")
    assert main(["resume", "--run-id", "c4"]) == 3
    assert "재개 차단" in capsys.readouterr().err


def test_error_stop_needs_approval_flag(fake_repo, capsys):
    rc = main(
        ["run", "--run-id", "c5", "--mock-permanent-error", "100", "--max-consecutive-errors", "4"]
    )
    assert rc == 0
    m = json.loads((runs(fake_repo) / "c5" / "run_manifest.json").read_text(encoding="utf-8"))
    assert m["status"] == "stopped_errors"
    assert main(["resume", "--run-id", "c5"]) == 6  # 승인 없이는 재개 불가
    assert "승인" in capsys.readouterr().err
    rc = main(["resume", "--run-id", "c5", "--approve-error-resume", "원인 확인 후 재시도"])
    assert rc == 0
    m = json.loads((runs(fake_repo) / "c5" / "run_manifest.json").read_text(encoding="utf-8"))
    assert m["status"] == "stopped_errors" and m["stop_policy"] == {"max_consecutive_errors": 4}


def test_existing_run_id_gives_clean_error_not_traceback(fake_repo, capsys):
    main(["run", "--run-id", "c6", "--stop-after", "2"])
    assert main(["run", "--run-id", "c6"]) == 2
    err = capsys.readouterr().err
    assert "이미 존재" in err and "Traceback" not in err


def test_cli_run_never_writes_outside_runs_evaluation_lab(fake_repo):
    main(["run", "--run-id", "c7", "--stop-after", "1"])
    top = sorted(p.name for p in fake_repo.iterdir())
    assert top == [".git", "runs"]
