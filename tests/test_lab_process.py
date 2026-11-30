"""실제 별도 프로세스 테스트: 강제 종료·커밋 경계 크래시·동시 생성/재개·export 중 종료·Ctrl+C.

모든 자식 프로세스는 이 테스트가 직접 만든 것이며 임시 디렉터리에서만 실행한다.
(검증: 감사 D-05/D-08/D-09 재현 → 수정 후 통과)
"""

import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab.export import verify_export

WORKER = str(Path(__file__).with_name("lab_worker.py"))
SRC = str(Path(__file__).resolve().parents[1] / "src")
WIN = sys.platform == "win32"


def spawn(args, env=None, flags=0, cwd=None):
    e = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": SRC, **(env or {})}
    return subprocess.Popen(
        [sys.executable, WORKER, *map(str, args)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        env=e,
        creationflags=flags,
        cwd=cwd,
    )


def finish(p, timeout=120):
    out, _ = p.communicate(timeout=timeout)
    return p.returncode, out


def snap(base, rid):
    con = sqlite3.connect(Path(base) / rid / "state.sqlite")
    con.row_factory = sqlite3.Row
    rows = {
        (r["round"], r["qid"]): (r["outcome"], r["ts"], r["digest"])
        for r in con.execute("SELECT * FROM grades")
    }
    n_resp = con.execute("SELECT COUNT(*) FROM responses").fetchone()[0]
    n_att = con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
    integ = con.execute("PRAGMA integrity_check").fetchone()[0]
    status = json.loads(con.execute("SELECT value FROM meta WHERE key='status'").fetchone()[0])
    con.close()
    return rows, n_resp, n_att, integ, status


def wait_for(p, marker):
    while True:
        line = p.stdout.readline()
        if not line or marker in line:
            return line


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    base = tmp_path_factory.mktemp("ref")
    rc, _ = finish(spawn(["run", "ref", base]))
    assert rc == 0
    rows, *_ = snap(base, "ref")
    return {k: v[0] for k, v in rows.items()}


def test_forced_kill_mid_run_then_resume(tmp_path, reference):
    p = spawn(["run", "k1", tmp_path], env={"SLEEP": "0.15"})
    wait_for(p, "[8/30")
    p.kill()  # 이 테스트가 만든 자식 프로세스만 종료
    p.wait()
    before, nresp, natt, integ, status = snap(tmp_path, "k1")
    assert integ == "ok" and status == "running" and len(before) == nresp == natt >= 8
    cp = json.loads((tmp_path / "k1" / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["completed"] in (len(before), len(before) - 1)  # 정상적인 체크포인트 지연
    rc, out = finish(spawn(["resume", "k1", tmp_path]))
    assert rc == 0, out
    after, nresp, natt, integ, status = snap(tmp_path, "k1")
    assert len(after) == nresp == natt == 30 and integ == "ok" and status == "completed"
    assert all(after[k] == v for k, v in before.items())  # 기존 완료 기록 불변(시각·digest 포함)
    assert {k: v[0] for k, v in after.items()} == reference  # 중단 없는 실행과 결과 동일
    assert verify_export(tmp_path / "k1")["state"] == "complete"


@pytest.mark.parametrize("when,committed", [("pre", 9), ("post", 10)])
def test_crash_at_commit_boundary(tmp_path, reference, when, committed):
    rid = f"c_{when}"
    rc, _ = finish(spawn(["run", rid, tmp_path], env={"CRASH": f"{when}:10"}))
    assert rc == 9
    rows, nresp, natt, integ, status = snap(tmp_path, rid)
    assert len(rows) == nresp == natt == committed  # 부분 저장 없음(응답·채점·시도 동시 커밋/롤백)
    assert integ == "ok" and status == "running"
    cp = json.loads((tmp_path / rid / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["completed"] == 9  # post 의 경우 checkpoint 가 1건 뒤처짐: 변조가 아니라 정상 지연
    rc, out = finish(spawn(["resume", rid, tmp_path]))
    assert rc == 0, out
    after, nresp, natt, integ, status = snap(tmp_path, rid)
    assert len(after) == nresp == natt == 30 and status == "completed"
    assert all(after[k] == v for k, v in rows.items())
    assert {k: v[0] for k, v in after.items()} == reference


@pytest.mark.parametrize("trial", range(5))
def test_concurrent_run_creation_has_one_winner_and_clean_loser(tmp_path, trial):
    ps = [spawn(["run", "race", tmp_path], env={"SLEEP": "0.05"}) for _ in range(2)]
    res = [finish(p) for p in ps]
    codes = sorted(rc for rc, _ in res)
    assert codes == [0, 2], res  # 승자 1, 패자는 안전한 설정 오류(2)
    for rc, out in res:
        assert "Traceback" not in out and "sqlite3" not in out
        if rc == 2:
            assert "이미 존재" in out or "CONFIG_ERROR" in out
    rows, nresp, natt, integ, status = snap(tmp_path, "race")
    assert len(rows) == nresp == natt == 30 and integ == "ok" and status == "completed"


def test_concurrent_resume_one_winner(tmp_path):
    finish(spawn(["run", "cr", tmp_path, 5]))
    ps = [spawn(["resume", "cr", tmp_path], env={"SLEEP": "0.1"}) for _ in range(2)]
    res = [finish(p) for p in ps]
    codes = sorted(rc for rc, _ in res)
    assert codes == [0, 4], res
    rows, nresp, natt, integ, status = snap(tmp_path, "cr")
    assert len(rows) == nresp == natt == 30 and status == "completed"
    con = sqlite3.connect(tmp_path / "cr" / "state.sqlite")
    assert (
        json.loads(con.execute("SELECT value FROM meta WHERE key='resume_count'").fetchone()[0])
        == 1
    )
    con.close()


def test_stale_lock_after_kill_is_released(tmp_path):
    p = spawn(["run", "sl", tmp_path], env={"SLEEP": "0.15"})
    wait_for(p, "[3/30")
    p.kill()
    p.wait()
    assert (tmp_path / "sl" / "run.lock").exists()  # 파일은 남아도
    rc, out = finish(spawn(["resume", "sl", tmp_path]))
    assert rc == 0, out  # OS 잠금은 해제되어 재획득 가능


def test_error_stop_resume_requires_approval_across_processes(tmp_path):
    rc, out = finish(spawn(["run", "es", tmp_path, "-", 3], env={"PERM": "100"}))
    assert "stopped_errors" in out
    rc, out = finish(spawn(["resume", "es", tmp_path], env={"PERM": "100"}))
    assert rc != 0 and "승인" in out
    assert len(snap(tmp_path, "es")[0]) == 3
    rc, out = finish(
        spawn(["resume", "es", tmp_path, "-", 3], env={"PERM": "100", "APPROVE": "원인 확인"})
    )
    assert "stopped_errors" in out and len(snap(tmp_path, "es")[0]) == 6


@pytest.mark.parametrize("crash_after_files", [2, 6, 9])
def test_kill_during_export_leaves_detectable_incomplete_set(tmp_path, crash_after_files):
    rc, _ = finish(spawn(["run", "ex", tmp_path, 4]))
    assert verify_export(tmp_path / "ex")["state"] == "complete"
    rc, _ = finish(spawn(["resume", "ex", tmp_path], env={"EXPORT_CRASH": str(crash_after_files)}))
    assert rc == 9  # export 게시 도중 강제 종료
    v = verify_export(tmp_path / "ex")
    assert v["state"] == "in_progress"  # 부분 산출물을 완료 결과로 오인하지 않음
    assert list(
        (tmp_path / "ex").glob(".export-*")
    )  # 남은 임시물(9 = 마지막 파일 게시 직후, complete manifest 이전)
    rows, nresp, natt, integ, status = snap(tmp_path, "ex")
    assert integ == "ok" and len(rows) == 30 and nresp == 30  # 원본(SQLite)은 온전
    from brag.evaluate.lab.export import export_all

    export_all(tmp_path / "ex")
    assert verify_export(tmp_path / "ex")["state"] == "complete"
    assert not list((tmp_path / "ex").glob(".export-*"))


@pytest.mark.skipif(not WIN, reason="CTRL_C_EVENT 는 Windows 전용 시뮬레이션")
def test_ctrl_c_event_delivery_is_safe_interrupt(tmp_path):
    """자식 콘솔 핸들러를 재활성화한 뒤 CTRL_C_EVENT 전달(대화형 키 입력이 아닌 신호 시뮬레이션)."""
    p = spawn(
        ["run", "cc", tmp_path],
        env={"SLEEP": "0.2", "CTRLC": "1"},
        flags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    wait_for(p, "[4/30")
    try:
        os.kill(p.pid, signal.CTRL_C_EVENT)
    except OSError:
        p.kill()
        p.wait()
        pytest.skip("이 환경에서는 CTRL_C_EVENT 를 전달할 수 없음(미검증으로 남김)")
    rc, out = finish(p, 60)
    rows, nresp, natt, integ, status = snap(tmp_path, "cc")
    assert status == "interrupted" and 4 <= len(rows) < 30 and len(rows) == nresp == natt
    assert (tmp_path / "cc" / "report.md").exists()
