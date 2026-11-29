# ruff: noqa: F811  (env 는 test_harness_resume_wire 에서 가져온 fixture)
"""PR #146 독립 코드 검수(ChatGPT, b6f66df) 결함 후보의 최소 반례와 회귀 시험. 합성 fixture 만 — API 호출 0.

반례는 모두 수정 전 코드에서 '수용'됨을 먼저 재현했다(1a~1h, 2a~2c, 3, 4). 이 시험은 수정 후 '거부·차단'을 단언한다.
1 반복 평가 계약(final_table) · 2 재개 계약(run_resume.prepare_run_dir) · 3 자산 무결성(asset_manifest·run_contract) · 4 동시 실행(run_lock).
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from exp_day5 import final_live
from exp_day5.final_table import RunContractError, summarize
from exp_day5.run_lock import LOCK_NAME, RunLockedError, pid_alive, run_lock
from exp_day5.run_resume import (
    ResumeBlockedError,
    ResumeConfigMismatchError,
    _write_once,
    asset_manifest,
    prepare_run_dir,
    read_rows,
    reconcile_run,
)
from tests.test_aggregation_integrity import FixedGrader, directory, item, items_of, record
from tests.test_harness_resume_wire import (  # noqa: F401
    FakePipe,
    env,
    make_run,
    run_main,
)

ROOT = Path(__file__).resolve().parents[1]
C = {
    "set": "max30",
    "arm": "v16",
    "eval_set_sha256": "a" * 64,
    "index_meta_sha256": "b" * 64,
    "assets": {
        "chunks": {"c.jsonl": "1" * 64},
        "index": {"index_meta.json": "2" * 64, "vector_batch_0000.json": "3" * 64},
    },
    "grade_contract": {"schema": 2, "policy": "p", "prompt_sha256": "4" * 64, "judge_model": "m"},
    "git_sha": "g" * 40,
}
ITEMS = items_of(item())


def mk(tmp, name, contract=C, *, cfg=None, run_id=None, rows=None):
    cfg = {"k": 1} if cfg is None else cfg
    d = directory(tmp, rows or [record(run_id=run_id or name)], name, config=cfg or None)
    if contract is not None:
        (d / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
    return d


def run(*dirs, **kw):
    return summarize(ITEMS, FixedGrader(), list(dirs), **kw)


# ═════════════ 1) 반복 평가 계약 ═════════════
@pytest.mark.parametrize(
    "change",
    [
        {"eval_set_sha256": "f" * 64},  # config.json 동일, 평가셋 SHA 상이
        {"grade_contract": {**C["grade_contract"], "prompt_sha256": "9" * 64}},  # Judge 계약 상이
        {"grade_contract": {**C["grade_contract"], "judge_model": "other"}},
        {"assets": {**C["assets"], "chunks": {"c.jsonl": "9" * 64}}},  # 데이터(청크) 계약 상이
        {
            "assets": {
                **C["assets"],
                "index": {"index_meta.json": "2" * 64, "vector_batch_0000.json": "9" * 64},
            }
        },  # 색인 벡터 상이
        {"index_meta_sha256": "9" * 64},
        {"arm": "cx"},
        {"timeout_mode": "harness60"},  # 새로 생긴 계약 키도 비교된다
    ],
)
def test_same_config_but_different_contract_is_not_an_independent_repeat(tmp_path, change):
    a = mk(tmp_path, "a")
    b = mk(tmp_path, "b", C | change)
    with pytest.raises(RunContractError, match="평가 계약이 다르다"):
        run(a, b)


def test_identical_contracts_in_distinct_runs_are_verified(tmp_path):
    r = run(mk(tmp_path, "a"), mk(tmp_path, "b"))
    assert (
        r["contract_status"] == "VERIFIED"
        and r["score_status"] == "COMPLETE_STRICT"
        and r["runs"] == 2
    )


def test_git_sha_difference_is_a_contract_difference_unless_explicitly_allowed(tmp_path):
    a, b = mk(tmp_path, "a"), mk(tmp_path, "b", C | {"git_sha": "z" * 40})
    with pytest.raises(RunContractError, match="allow_git_change"):
        run(a, b)
    assert run(a, b, allow_git_change=True)["contract_status"] == "VERIFIED"
    with pytest.raises(RunContractError):  # git 만 허용한 것이지 다른 계약 차이는 아니다
        run(
            a,
            mk(tmp_path, "c", C | {"git_sha": "z" * 40, "eval_set_sha256": "f" * 64}),
            allow_git_change=True,
        )


def test_legacy_and_new_strict_records_cannot_be_mixed(tmp_path):
    legacy, new = mk(tmp_path, "old", None), mk(tmp_path, "new")
    for order in ((legacy, new), (new, legacy)):
        with pytest.raises(RunContractError, match="일부 회차에만"):
            run(*order)
    with pytest.raises(RunContractError, match="일부 회차에만"):
        run(*order, historical_replay=True)  # 역사적 재현 모드도 구형·신규 혼합은 금지


def test_legacy_only_requires_explicit_historical_mode_when_a_formal_evaluation_demands_a_contract(
    tmp_path,
):
    a, b = mk(tmp_path, "a", None), mk(tmp_path, "b", None)
    with pytest.raises(RunContractError, match="contract.json\)이 없다"):
        run(a, b, require_contract=True)
    r = run(a, b, require_contract=True, historical_replay=True)
    assert (
        r["score_status"] == "HISTORICAL_REPLAY_NO_CONTRACT" and r["contract_status"] == "ABSENT"
    )  # 신규 strict 와 구분
    default = run(a, b)  # 하위 호환: 요구하지 않으면 기존 동작(합성·구형 입력)
    assert default["score_status"] == "COMPLETE_STRICT" and default["contract_status"] == "ABSENT"


def test_missing_snapshot_or_contract_files(tmp_path):
    with pytest.raises(RunContractError, match="config.json.*일부 회차에만"):
        run(mk(tmp_path, "a", None), mk(tmp_path, "b", None, cfg={}))  # 첫 회차만 config 있음
    only_contract = mk(tmp_path, "c", C, cfg={})
    only_contract2 = mk(tmp_path, "d", C, cfg={})
    with pytest.raises(RunContractError, match="config.json 이 없다"):
        run(only_contract, only_contract2)
    bad = mk(tmp_path, "e")
    (bad / "contract.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RunContractError, match="훼손"):
        run(bad, mk(tmp_path, "f"))


def test_two_run_ids_inside_one_run_are_rejected(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(
        tmp_path, [record("q1", run_id="r1"), record("q2", run_id="r2")], "mixed", config={"k": 1}
    )
    with pytest.raises(RunContractError, match="서로 다른 run_id 가 섞였다"):
        summarize(its, FixedGrader(), [d])


def test_copy_of_a_run_is_rejected_even_when_run_ids_are_missing(tmp_path):
    rows = [
        {"qid": "q1", "status": "answered", "answer": "alpha", "citations": ["laser_ko:p0001:0001"]}
    ]  # run_id 없음
    d = directory(tmp_path, rows, "orig", config={"k": 1})
    shutil.copytree(d, tmp_path / "copy")
    with pytest.raises(RunContractError, match="바이트 단위로 같다"):
        run(d, tmp_path / "copy")
    # 복사본에 같은 run_id 가 있으면 run_id 중복으로도 잡힌다
    d2 = mk(tmp_path, "o2", run_id="same")
    shutil.copytree(d2, tmp_path / "c2")
    with pytest.raises(RunContractError, match="run_id 중복"):
        run(d2, tmp_path / "c2")


def test_api_subdirectories_use_the_parent_contract(tmp_path):
    runs = []
    for name, c in (("a", C), ("b", C | {"eval_set_sha256": "f" * 64})):
        d = mk(tmp_path, name, c)
        sub = d / "api"
        sub.mkdir()
        shutil.copy(d / "records.jsonl", sub / "records.jsonl")
        runs.append(sub)
    with pytest.raises(RunContractError, match="평가 계약이 다르다"):
        run(*runs)


# ═════════════ 2) 재개 계약 불변성 ═════════════
SNAP = {"generation": {"prompt_version": "v16"}}


def snap_files(d):
    return {f.relative_to(d).as_posix(): f.read_bytes() for f in d.rglob("*") if f.is_file()}


@pytest.mark.parametrize("which", ["records.jsonl", "trace.jsonl", "api/records.jsonl"])
def test_existing_run_data_without_contract_is_never_continued_nor_given_a_retroactive_contract(
    tmp_path, which
):
    d = tmp_path / "run"
    (d / which).parent.mkdir(parents=True)
    (d / which).write_text(json.dumps({"qid": "q1"}) + "\n", encoding="utf-8")
    (d / "config.json").write_text(json.dumps(SNAP), encoding="utf-8")
    before = snap_files(d)
    with pytest.raises(ResumeBlockedError, match="contract.json 이 없다"):
        prepare_run_dir(d, SNAP, C)
    assert (
        not (d / "contract.json").exists() and snap_files(d) == before
    )  # 소급 생성·기존 기록 변경 없음


def test_interrupted_initialisation_without_any_run_data_completes_the_contract(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    (d / "config.json").write_text(json.dumps(SNAP), encoding="utf-8")  # config 만 쓰고 종료
    assert prepare_run_dir(d, SNAP, C) == "created"
    assert json.loads((d / "contract.json").read_text(encoding="utf-8")) == C
    assert prepare_run_dir(d, SNAP, C) == "resumed"
    other = tmp_path / "run2"
    other.mkdir()
    (other / "config.json").write_text(json.dumps({"changed": 1}), encoding="utf-8")
    with pytest.raises(
        ResumeConfigMismatchError
    ):  # 다른 설정이면 초기화 중단 폴더도 이어 쓰지 않는다
        prepare_run_dir(other, SNAP, C)
    assert not (other / "contract.json").exists()


@pytest.mark.parametrize("with_records", [False, True])
def test_contract_without_config_is_always_blocked(tmp_path, with_records):
    d = tmp_path / "run"
    d.mkdir()
    (d / "contract.json").write_text(json.dumps(C), encoding="utf-8")
    if with_records:
        (d / "records.jsonl").write_text('{"qid":"q1"}\n', encoding="utf-8")
    with pytest.raises(ResumeBlockedError, match="contract.json 만 있고"):
        prepare_run_dir(d, SNAP, C)
    assert not (d / "config.json").exists()


def test_records_without_config_and_contract_is_blocked_and_changed_contract_mismatches(tmp_path):
    d = make_run(tmp_path)
    with pytest.raises(ResumeBlockedError, match="config.json 이 없어"):
        prepare_run_dir(d, SNAP, C)
    ok = tmp_path / "ok"
    assert prepare_run_dir(ok, SNAP, C) == "created"
    with pytest.raises(ResumeConfigMismatchError, match="평가 계약이 바뀌었다"):
        prepare_run_dir(ok, SNAP, C | {"eval_set_sha256": "f" * 64})
    assert prepare_run_dir(ok, SNAP, C | {"git_sha": "x" * 40}, allow_git_change=True) == "resumed"


def test_write_once_never_overwrites(tmp_path):
    p = tmp_path / "x.json"
    assert _write_once(p, {"a": 1}) is True
    assert _write_once(p, {"a": 2}) is False
    assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1} and not list(
        tmp_path.glob("*.tmp")
    )


# ═════════════ 3) 실제 자산 무결성 ═════════════
def make_assets(tmp):
    (tmp / "idx").mkdir(parents=True, exist_ok=True)
    (tmp / "chunks.jsonl").write_text('{"chunk_id":"c1","text":"alpha"}\n', encoding="utf-8")
    (tmp / "idx" / "index_meta.json").write_text('{"dimension":1536}', encoding="utf-8")
    (tmp / "idx" / "vector_batch_0000.json").write_text("[[0.1,0.2]]", encoding="utf-8")
    return {"data": {"chunks": str(tmp / "chunks.jsonl"), "index_dir": str(tmp / "idx")}}


class G:
    model = "judge-x"


def contract_of(cfg, ev):
    with patch.object(final_live, "SETS", {"max30": str(ev)}):
        return final_live.run_contract(cfg, "max30", "sha", G())


def test_asset_manifest_hashes_chunks_every_index_file_and_facts(tmp_path):
    cfg = make_assets(tmp_path)
    (tmp_path / "facts.jsonl").write_text("{}", encoding="utf-8")
    cfg["optimization"] = {"selector": {"facts": str(tmp_path / "facts.jsonl")}}
    m = asset_manifest(cfg)
    assert set(m["chunks"]) == {"chunks.jsonl"} and set(m["index"]) == {
        "index_meta.json",
        "vector_batch_0000.json",
    }
    assert set(m["facts"]) == {"selector:facts.jsonl"} and all(
        len(v) == 64 for v in m["index"].values()
    )
    assert asset_manifest(cfg) == m  # 결정론
    assert asset_manifest(
        {"data": {"chunks": str(tmp_path / "none"), "index_dir": str(tmp_path / "noidx")}}
    ) == {
        "chunks": {"missing": "none"},
        "index": {"missing": "noidx"},
    }  # 없는 자산은 조용히 건너뛰지 않는다


@pytest.mark.parametrize("target", ["chunks.jsonl", "idx/vector_batch_0000.json"])
def test_changed_chunk_or_vector_content_with_same_path_and_same_meta_breaks_the_contract(
    tmp_path, target
):
    cfg = make_assets(tmp_path)
    ev = tmp_path / "eval.jsonl"
    ev.write_text("{}", encoding="utf-8")
    before = contract_of(cfg, ev)
    assert before["index_meta_sha256"] and "assets" in before
    run_dir = tmp_path / "run"
    assert prepare_run_dir(run_dir, SNAP, before) == "created"
    f = tmp_path / target
    f.write_text(
        f.read_text(encoding="utf-8").replace("alpha", "bravo").replace("0.1", "0.9"),
        encoding="utf-8",
    )  # 길이 같은 내용 변경
    after = contract_of(cfg, ev)
    assert (
        after["index_meta_sha256"] == before["index_meta_sha256"]
    )  # 예전 방식(메타 해시)으로는 구별되지 않는다
    assert after["assets"] != before["assets"]
    with pytest.raises(ResumeConfigMismatchError, match="assets"):
        prepare_run_dir(run_dir, SNAP, after)  # 재개 차단
    a = mk(tmp_path, "ra", before)
    b = mk(tmp_path, "rb", after)
    with pytest.raises(RunContractError, match="assets"):
        run(a, b)  # 집계 차단


def test_removed_index_file_changes_the_manifest(tmp_path):
    cfg = make_assets(tmp_path)
    m1 = asset_manifest(cfg)
    (tmp_path / "idx" / "vector_batch_0000.json").unlink()
    assert asset_manifest(cfg) != m1


# ═════════════ 4) 동시 실행 ═════════════
def test_run_lock_is_exclusive_across_threads_reentrant_in_one_thread_and_released_on_error(
    tmp_path,
):
    d = tmp_path / "out"
    with run_lock(d):
        assert (d / LOCK_NAME).exists()
        with run_lock(d):  # 같은 스레드 재진입
            pass
        box = {}

        def other():
            try:
                with run_lock(d):
                    box["got"] = True
            except RunLockedError as e:
                box["err"] = str(e)

        t = threading.Thread(target=other)
        t.start()
        t.join()
        assert "got" not in box and "다른 스레드" in box["err"]
    assert not (d / LOCK_NAME).exists()  # 해제
    with pytest.raises(ValueError), run_lock(d):
        raise ValueError("boom")
    assert not (d / LOCK_NAME).exists()  # 예외에서도 해제


def hold_in_child(d):
    code = (
        f"import sys; sys.path[:0]=[{str(ROOT / 'src')!r},{str(ROOT)!r}]\n"
        "from pathlib import Path\nfrom exp_day5.run_lock import run_lock\n"
        f"with run_lock(Path({str(d)!r})):\n    print('ACQUIRED', flush=True)\n    sys.stdin.readline()\n"
    )
    p = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert p.stdout.readline().strip() == "ACQUIRED"
    return p


def test_run_lock_blocks_a_second_process_and_never_breaks_a_live_owner(tmp_path):
    d = tmp_path / "out"
    child = hold_in_child(d)
    try:
        with pytest.raises(RunLockedError, match="다른 실행자가 사용 중"):
            with run_lock(d):
                pytest.fail("두 번째 프로세스가 같은 실행 폴더를 쥐었다")
        with pytest.raises(
            RunLockedError, match="다른 실행자가 사용 중"
        ):  # 소유 프로세스가 살아 있으면 break_stale 도 거부
            with run_lock(d, break_stale=True):
                pytest.fail("살아 있는 소유자의 잠금을 깼다")
        assert pid_alive(child.pid)
    finally:
        child.stdin.write("\n")
        child.stdin.close()
        child.wait(timeout=20)
    with run_lock(d):  # 소유자가 끝나면 얻을 수 있다
        pass


def test_stale_lock_is_not_stolen_automatically_only_by_explicit_break(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    d = tmp_path / "out"
    d.mkdir()
    (d / LOCK_NAME).write_text(
        json.dumps({"pid": p.pid, "host": socket.gethostname(), "token": "dead", "created_at": 0}),
        encoding="utf-8",
    )
    assert not pid_alive(p.pid)
    with pytest.raises(RunLockedError, match="stale"):
        with run_lock(d):
            pass
    assert (d / LOCK_NAME).exists()  # 자동으로 지우지 않았다
    with run_lock(
        d, break_stale=True
    ):  # 같은 호스트에서 소유 프로세스가 없음이 확인된 경우에만 명시적으로
        pass
    other_host = tmp_path / "out2"
    other_host.mkdir()
    (other_host / LOCK_NAME).write_text(
        json.dumps({"pid": p.pid, "host": "another-host", "token": "x", "created_at": 0}),
        encoding="utf-8",
    )
    with pytest.raises(RunLockedError):  # 다른 호스트의 잠금은 pid 로 판단할 수 없어 깨지 않는다
        with run_lock(other_host, break_stale=True):
            pass


def race_prepare(d):
    bar = threading.Barrier(2)
    out, errs = [], []

    def worker():
        bar.wait(timeout=5)
        try:
            out.append(prepare_run_dir(d, SNAP, C))
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out, errs


def test_concurrent_initialisation_leaves_one_consistent_config_and_contract(tmp_path):
    for i in range(10):
        d = tmp_path / f"run{i}"
        out, errs = race_prepare(d)
        assert not errs and set(out) <= {"created", "resumed"} and "created" in out
        assert json.loads((d / "config.json").read_text(encoding="utf-8")) == SNAP
        assert json.loads((d / "contract.json").read_text(encoding="utf-8")) == C
        assert not list(d.glob("*.tmp"))


def test_two_concurrent_api_repairs_cannot_duplicate_rows(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    (d / "records.jsonl").write_text(json.dumps({"qid": "q1"}) + "\n", encoding="utf-8")
    (d / "trace.jsonl").write_text(json.dumps({"qid": "q1"}) + "\n", encoding="utf-8")
    inside, release = threading.Event(), threading.Event()
    box = {}

    def slow_convert(raw):
        inside.set()
        release.wait(timeout=10)
        return {"qid": raw["qid"], "answer": "x"}

    def first():
        box["first"] = reconcile_run(d, slow_convert)

    t = threading.Thread(target=first)
    t.start()
    assert inside.wait(timeout=10)
    with pytest.raises(RunLockedError):  # 첫 복구가 끝나기 전에 두 번째 복구는 시작하지 못한다
        reconcile_run(d, lambda raw: {"qid": raw["qid"]})
    release.set()
    t.join()
    assert box["first"]["repaired_api"] == ["q1"]
    assert len(read_rows(d / "api" / "records.jsonl")) == 1  # 수정 전: 2(재현 4)
    assert reconcile_run(d, lambda raw: pytest.fail("복구 대상 없음"))["repaired_api"] == []


def test_a_second_runner_on_the_same_out_directory_is_refused_before_anything_is_written(env):
    holding, release = threading.Event(), threading.Event()

    def holder():
        with run_lock(env.out):
            holding.set()
            release.wait(timeout=20)

    t = threading.Thread(target=holder)
    t.start()
    assert holding.wait(timeout=10)
    box = {}

    def second():
        try:
            run_main(env, FakePipe(env.cfg))
        except RunLockedError as e:
            box["err"] = str(e)

    s = threading.Thread(target=second)
    s.start()
    s.join(timeout=30)
    release.set()
    t.join()
    assert "다른 스레드" in box["err"] or "사용 중" in box["err"]
    assert not any(p for p in env.out.glob("*/*/r*"))  # 아무 실행 폴더도 만들지 않았다


def test_runner_releases_the_lock_after_finishing(env):
    run_main(env, FakePipe(env.cfg))
    assert not (env.out / LOCK_NAME).exists()
    run_main(env, FakePipe(env.cfg))  # 두 번째 실행(재개)도 가능
    assert not (env.out / LOCK_NAME).exists()


def test_manifest_is_not_cached_so_same_length_content_changes_are_never_missed(tmp_path):
    """같은 길이로 바뀐 파일이 (파일 시스템 수정시각 해상도 안에서) 이전 해시로 보이는 캐시 오류를 막는다 — 매번 다시 해시한다."""
    cfg = make_assets(tmp_path)
    f = tmp_path / "idx" / "vector_batch_0000.json"
    seen = {asset_manifest(cfg)["index"]["vector_batch_0000.json"]}
    for i in range(20):  # 수정시각이 같은 틱에 몰려도 매번 다른 내용은 다른 해시
        f.write_text(f"[[0.{i % 10}{i // 10}]]", encoding="utf-8")
        seen.add(asset_manifest(cfg)["index"]["vector_batch_0000.json"])
    assert len(seen) == 21
