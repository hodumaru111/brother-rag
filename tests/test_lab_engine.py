import json
import sqlite3

import pytest
from lab_helpers import ZERO, cfg, no_network, quiet  # noqa: F401

from brag.evaluate.lab import engine as eng
from brag.evaluate.lab.adapters.mock import MockAdapter
from brag.evaluate.lab.config import ConfigError, MockProfile, StopConditions
from brag.evaluate.lab.contracts import (
    AdapterError,
    AdapterPermanentError,
    AdapterResponse,
    AdapterTimeout,
    Difficulty,
    Mode,
)
from brag.evaluate.lab.engine import (
    CodeChangeError,
    IntegrityError,
    ResumePolicyError,
    SystemRunError,
    resume_run,
    run_active,
    start_run,
)
from brag.evaluate.lab.storage import LockedError, RunLock, Store

BASE = {}


@pytest.fixture(autouse=True)
def _base(tmp_path):
    BASE["dir"] = tmp_path
    yield


def run(c, stop=None, adapter=None):
    return start_run(c, stop, adapter, emit=quiet, base_dir=BASE["dir"])


def again(run_id, stop=None, adapter=None, **kw):
    return resume_run(run_id, stop, adapter, emit=kw.pop("emit", quiet), base_dir=BASE["dir"], **kw)


def counts(out):
    s = Store(out)
    try:
        return len(s.done_keys()), s.counts(), s.totals()
    finally:
        s.close()


@pytest.mark.parametrize(
    "mode,n",
    [(Mode.QUICK, 30), (Mode.STANDARD, 50), (Mode.FULL, 100), (Mode.CUSTOM, 45)],
)
def test_integration_modes(mode, n):
    r = run(cfg(mode=mode, questions=n))
    assert r.status == "completed"
    done, c, tot = counts(r.out_dir)
    assert done == n == sum(c.values())
    assert c["CORRECT"] == n  # 오류 주입 0 → 규칙 풀이가 모두 정답(채점기와 독립 구현)
    assert tot["real_api_calls"] == 0 and tot["real_input_tokens"] == 0


def test_repeat_three_rounds():
    r = run(cfg(repeat=3, mock=MockProfile()))
    done, c, _ = counts(r.out_dir)
    assert done == 90 == sum(c.values())
    s = Store(r.out_dir)
    assert {x[0] for x in s.conn.execute("SELECT DISTINCT round FROM exam_items")} == {0, 1, 2}
    rounds = s.get_meta("rounds")
    assert [x["round"] for x in rounds] == [0, 1, 2] and len({x["seed"] for x in rounds}) == 3
    assert len({x["exam_sha256"] for x in rounds}) == 3
    s.close()


@pytest.mark.parametrize("d", [Difficulty.LOW, Difficulty.MID, Difficulty.HIGH])
def test_single_difficulty(d):
    r = run(cfg(difficulty=d))
    s = Store(r.out_dir)
    got = {x[0] for x in s.conn.execute("SELECT DISTINCT difficulty FROM exam_items")}
    s.close()
    assert got == {d.value}


def test_stop_then_resume_preserves_records():
    c = cfg(mock=MockProfile())
    r = run(c, StopConditions(stop_after=7))
    assert r.status == "stopped_early" and r.processed_now == 7
    out = r.out_dir
    s = Store(out)
    first7 = s.conn.execute("SELECT qid,outcome,ts,digest FROM grades ORDER BY ts, qid").fetchall()
    s.close()
    r2 = again(c.run_id)
    assert r2.status == "completed" and r2.processed_now == 23
    done, cnt, _ = counts(out)
    assert done == 30 == sum(cnt.values())
    s = Store(out)
    for row in first7:
        q = "SELECT outcome, ts, digest FROM grades WHERE qid=? AND round=0"
        now = s.conn.execute(q, (row["qid"],)).fetchone()
        assert (now["outcome"], now["ts"], now["digest"]) == (
            row["outcome"],
            row["ts"],
            row["digest"],
        )
    assert s.get_meta("resume_count") == 1
    assert s.conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 30
    s.close()
    r3 = again(c.run_id)  # 완료된 실행 재개: 중복 기록 없음
    assert r3.processed_now == 0 and counts(out)[0] == 30


def test_stop_file_interrupts_safely():
    c = cfg()

    class Stopper(MockAdapter):
        def answer(self, q, attempt):
            if q.qid == "Q005":
                (BASE["dir"] / c.run_id / "STOP").write_text("x")
            return super().answer(q, attempt)

    r = run(c, adapter=Stopper(c.mock, c.seed))
    assert r.status == "interrupted"
    assert counts(r.out_dir)[0] == 5 and (r.out_dir / "report.md").exists()
    r2 = again(c.run_id)
    assert r2.status == "completed" and counts(r2.out_dir)[0] == 30


class Flaky:
    name, version, is_mock = "flaky", "t", True

    def __init__(self, kind, always=False):
        self.kind, self.always, self.calls = kind, always, []

    def answer(self, q, attempt):
        self.calls.append((q.qid, attempt))
        if self.kind == "transient" and (self.always or attempt == 0):
            raise AdapterError("t")
        if self.kind == "permanent":
            raise AdapterPermanentError("p")
        if self.kind == "timeout":
            raise AdapterTimeout("to")
        return AdapterResponse(answer="최종답: 0\n설명: x", synthetic_tokens=1)


def test_transient_retry_once_and_recorded():
    ad = Flaky("transient")
    r = run(cfg(), adapter=ad)
    assert r.status == "completed" and max(a for _, a in ad.calls) == 1
    s = Store(r.out_dir)
    q = "SELECT COUNT(*) FROM attempts WHERE status='%s'"
    assert s.conn.execute(q % "transient_error").fetchone()[0] == 30
    assert s.conn.execute(q % "ok").fetchone()[0] == 30
    s.close()


def test_retry_upper_bound_is_exactly_one_retry():
    """영구 일시 오류: 문항당 정확히 2회(최초+재시도 1회). 상한을 키우는 변이(M05)를 잡는다."""
    ad = Flaky("transient", always=True)
    r = run(cfg(), adapter=ad)
    per_item = {}
    for qid, attempt in ad.calls:
        per_item.setdefault(qid, []).append(attempt)
    assert len(per_item) == 30 and all(v == [0, 1] for v in per_item.values())
    _, c, _ = counts(r.out_dir)
    assert c["ERROR"] == 30  # 분모에서 빠지지 않고 오류로 남음


def test_max_retries_zero_means_single_attempt():
    ad = Flaky("transient", always=True)
    run(cfg(max_retries=0), adapter=ad)
    assert all(a == 0 for _, a in ad.calls) and len(ad.calls) == 30


def test_permanent_error_not_retried():
    ad = Flaky("permanent")
    run(cfg(), adapter=ad)
    assert all(a == 0 for _, a in ad.calls) and len(ad.calls) == 30


def test_timeout_recorded_and_not_retried_by_default():
    ad = Flaky("timeout")
    r = run(cfg(), adapter=ad)
    assert len(ad.calls) == 30
    assert counts(r.out_dir)[1]["TIMEOUT"] == 30
    ad2 = Flaky("timeout")
    run(cfg("t2", retry_on_timeout=True), adapter=ad2)
    assert len(ad2.calls) == 60  # 명시적으로 켠 경우에만 1회 재시도


def test_wrong_answers_are_not_retried():
    ad = Flaky("ok")
    run(cfg(), adapter=ad)
    assert len(ad.calls) == 30


def test_not_run_distinct_from_wrong():
    r = run(cfg(), StopConditions(stop_after=5))
    from brag.evaluate.lab.export import summarize

    s = Store(r.out_dir)
    summ = summarize(s)
    s.close()
    assert summ["planned"] == 30 and summ["executed"] == 5 and summ["not_run"] == 25
    assert summ["outcomes"]["WRONG"] == 0
    assert summ["mock_accuracy_over_planned"] == round(5 / 30, 4)


def test_error_injection_run():
    c = cfg(mock=MockProfile(transient_error=10, permanent_error=5, timeout=5), seed=3)
    r = run(c)
    assert r.status == "completed"
    done, cnt, _ = counts(r.out_dir)
    assert done == 30 and cnt["ERROR"] + cnt["TIMEOUT"] >= 1
    s = Store(r.out_dir)
    assert s.conn.execute("SELECT COUNT(*) FROM attempts WHERE status!='ok'").fetchone()[0] >= 1
    s.close()


# ── D-02 예기치 못한 예외·응답 계약 위반 ──────────────────────────────────


class Boom:
    name, version, is_mock = "boom", "t", True

    def __init__(self, exc, at="Q007"):
        self.exc, self.at = exc, at

    def answer(self, q, attempt):
        if q.qid == self.at:
            raise self.exc
        return AdapterResponse(answer="최종답: 0\n설명: x")


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("secret-token-abc"),
        ValueError("x"),
        TypeError("x"),
        KeyError("k"),
        OSError("o"),
    ],
)
def test_unexpected_exception_is_recorded_as_item_error_and_run_continues(exc):
    r = run(cfg(), adapter=Boom(exc))
    assert r.status == "completed"
    s = Store(r.out_dir)
    g = s.conn.execute("SELECT * FROM grades WHERE qid='Q007'").fetchone()
    a = s.conn.execute("SELECT * FROM attempts WHERE qid='Q007'").fetchall()
    assert (g["outcome"], g["error_type"]) == ("ERROR", "execution_error")
    assert [x["status"] for x in a] == ["unexpected_error"] and a[0]["error"] == type(exc).__name__
    assert s.conn.execute("SELECT COUNT(*) FROM grades").fetchone()[0] == 30
    blob = json.dumps(
        [tuple(x) for x in s.conn.execute("SELECT * FROM attempts")], ensure_ascii=False
    )
    blob += json.dumps(
        [tuple(x) for x in s.conn.execute("SELECT * FROM grades")], ensure_ascii=False
    )
    assert "secret-token-abc" not in blob  # 예외 메시지는 기록하지 않는다
    s.close()
    assert "secret-token-abc" not in (r.out_dir / "token_usage.csv").read_text(encoding="utf-8-sig")


def test_resume_is_not_stuck_on_poison_item():
    c = cfg()
    r = run(c, StopConditions(stop_after=3), Boom(RuntimeError("x"), "Q002"))
    assert counts(r.out_dir)[1]["ERROR"] == 1
    r2 = again(c.run_id, adapter=Boom(RuntimeError("x"), "Q002"))
    assert r2.status == "completed" and counts(r2.out_dir)[0] == 30  # 같은 문항에서 멈추지 않음


class Bad:
    name, version, is_mock = "bad", "t", True

    def __init__(self, make):
        self.make = make

    def answer(self, q, attempt):
        return self.make(q)


@pytest.mark.parametrize(
    "make,code",
    [
        (lambda q: AdapterResponse(answer="x", citations=None), "citations_type"),
        (lambda q: AdapterResponse(answer=37), "answer_type"),
        (lambda q: AdapterResponse(answer=None), "answer_type"),
        (lambda q: AdapterResponse(answer="x", refused="yes"), "refused_type"),
        (lambda q: AdapterResponse(answer="x", citations=[1]), "citations_type"),
        (lambda q: AdapterResponse(answer="x", synthetic_tokens=-1), "synthetic_tokens_value"),
        (
            lambda q: AdapterResponse(answer="x", synthetic_tokens=float("nan")),
            "synthetic_tokens_value",
        ),
        (lambda q: AdapterResponse(answer="x", synthetic_tokens=True), "synthetic_tokens_value"),
        (lambda q: AdapterResponse(answer="x", real_input_tokens=5), "mock_reported_real_usage"),
        (lambda q: AdapterResponse(answer="x", real_api_calls=1), "mock_reported_real_usage"),
        (lambda q: AdapterResponse(answer="x", latency_ms=float("inf")), "latency_value"),
        (lambda q: AdapterResponse(answer="x", latency_ms=-1.0), "latency_value"),
        (lambda q: "just a string", "response_type"),
        (lambda q: None, "response_type"),
        (lambda q: {"answer": "x"}, "response_type"),
    ],
)
def test_invalid_adapter_response_is_item_error(make, code):
    r = run(cfg(), StopConditions(stop_after=2), Bad(make))
    s = Store(r.out_dir)
    g = s.conn.execute("SELECT * FROM grades ORDER BY ts LIMIT 1").fetchone()
    a = s.conn.execute("SELECT * FROM attempts ORDER BY id LIMIT 1").fetchone()
    assert g["outcome"] == "ERROR" and a["status"] == "invalid_response" and a["error"] == code
    assert s.conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 0
    s.close()


def test_real_usage_from_non_mock_adapter_is_accepted_and_recorded_separately():
    class Real:
        name, version, is_mock = "real", "t", False

        def answer(self, q, attempt):
            return AdapterResponse(
                answer="최종답: 0\n설명: x",
                real_api_calls=1,
                real_input_tokens=10,
                real_output_tokens=3,
            )

    r = run(cfg(), StopConditions(stop_after=2), Real())
    tot = counts(r.out_dir)[2]
    assert (
        tot["real_api_calls"] == 2
        and tot["real_input_tokens"] == 20
        and tot["synthetic_tokens"] == 0
    )


def test_grading_exception_becomes_item_error(monkeypatch):
    real = eng.grade_response

    def flaky(r, qid, gold, resp):
        if qid == "Q004":
            raise RuntimeError("grader bug")
        return real(r, qid, gold, resp)

    monkeypatch.setattr(eng, "grade_response", flaky)
    r = run(cfg())
    s = Store(r.out_dir)
    g = s.conn.execute("SELECT * FROM grades WHERE qid='Q004'").fetchone()
    st = [
        x["status"]
        for x in s.conn.execute("SELECT status FROM attempts WHERE qid='Q004' ORDER BY id")
    ]
    assert g["outcome"] == "ERROR" and st == ["ok", "grading_error"]
    assert s.conn.execute("SELECT COUNT(*) FROM responses WHERE qid='Q004'").fetchone()[0] == 0
    s.close()


def test_control_flow_exceptions_are_not_swallowed():
    class Interrupt:
        name, version, is_mock = "i", "t", True

        def answer(self, q, attempt):
            if q.qid == "Q003":
                raise KeyboardInterrupt
            return AdapterResponse(answer="최종답: 0\n설명: x")

    c = cfg()
    with pytest.raises(KeyboardInterrupt):
        run(c, adapter=Interrupt())
    out = BASE["dir"] / c.run_id
    s = Store(out)
    assert len(s.done_keys()) == 2 and s.get_meta("status") == "interrupted"  # 안전 종료·기록 보존
    s.close()

    class Exit(Interrupt):
        def answer(self, q, attempt):
            raise SystemExit(3)

    with pytest.raises(SystemExit):
        run(cfg("sx"), adapter=Exit())


def test_database_failure_is_system_error_not_item_error(monkeypatch):
    c = cfg()
    calls = {"n": 0}
    real = Store.record_item

    def failing(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 4:
            raise sqlite3.OperationalError("disk I/O error")
        return real(self, *a, **k)

    monkeypatch.setattr(Store, "record_item", failing)
    with pytest.raises(SystemRunError):
        run(c)
    s = Store(BASE["dir"] / c.run_id)
    assert len(s.done_keys()) == 3  # 3건은 보존, 4번째를 ERROR 로 둔갑시키지 않음
    assert s.get_meta("status") == "aborted_system_error"
    s.close()


# ── D-03 반복 오류 중단과 재개 정책 ───────────────────────────────────────


def test_error_stop_requires_explicit_approval_to_resume():
    c = cfg()
    r = run(c, StopConditions(max_consecutive_errors=3), Flaky("permanent"))
    assert r.status == "stopped_errors" and r.processed_now == 3
    with pytest.raises(ResumePolicyError, match="승인"):
        again(c.run_id, adapter=Flaky("permanent"))
    with pytest.raises(ResumePolicyError):
        again(c.run_id, adapter=Flaky("permanent"), approve_error_resume="   ")
    assert counts(r.out_dir)[0] == 3  # 승인 없이는 아무 문항도 추가 실패 처리되지 않음


def test_approved_resume_keeps_stop_policy_and_records_audit_trail():
    c = cfg()
    r = run(c, StopConditions(max_consecutive_errors=3), Flaky("permanent"))
    r2 = again(c.run_id, adapter=Flaky("permanent"), approve_error_resume="원인 점검 후 재시도")
    assert r2.status == "stopped_errors" and r2.processed_now == 3  # 정책(3회)이 그대로 승계
    assert counts(r.out_dir)[0] == 6
    s = Store(r.out_dir)
    ev = [
        json.loads(e["detail"])
        for e in s.conn.execute(
            "SELECT * FROM events WHERE kind='resume_after_error_stop_approved'"
        )
    ]
    assert (
        ev
        and ev[0]["previous_reason"] == "연속 오류 3회"
        and ev[0]["reason"] == "원인 점검 후 재시도"
    )
    assert s.get_meta("stop_policy") == {"max_consecutive_errors": 3}
    assert (
        s.conn.execute("SELECT COUNT(*) FROM attempts WHERE status='permanent_error'").fetchone()[0]
        == 6
    )
    s.close()


def test_manual_stop_resume_inherits_error_counter_and_policy():
    c = cfg()

    class FailFirst(MockAdapter):
        def answer(self, q, attempt):
            if q.qid in ("Q001", "Q002"):
                raise AdapterPermanentError("x")
            return super().answer(q, attempt)

    r = run(c, StopConditions(stop_after=2, max_consecutive_errors=3), FailFirst(c.mock, c.seed))
    assert r.status == "stopped_early"
    # 수동 재개: 연속 오류 2건이 이어지므로 한 번 더 실패하면 정책(3)에 걸린다
    r2 = again(c.run_id, adapter=Flaky("permanent"))
    assert r2.status == "stopped_errors" and r2.processed_now == 1


def test_changing_stop_policy_needs_reason_and_is_recorded():
    c = cfg()
    run(c, StopConditions(stop_after=2, max_consecutive_errors=3))
    with pytest.raises(ResumePolicyError, match="사유"):
        again(c.run_id, StopConditions(stop_after=1, max_consecutive_errors=10))
    again(
        c.run_id,
        StopConditions(stop_after=1, max_consecutive_errors=10),
        policy_reason="임계 상향 검토",
    )
    s = Store(BASE["dir"] / c.run_id)
    ev = [
        json.loads(e["detail"])
        for e in s.conn.execute("SELECT * FROM events WHERE kind='stop_policy_changed'")
    ]
    assert ev == [{"before": 3, "after": 10, "reason": "임계 상향 검토"}]
    assert s.get_meta("stop_policy") == {"max_consecutive_errors": 10}
    s.close()


# ── 무결성·코드 fingerprint ───────────────────────────────────────────────


def test_tamper_gold_file_blocks_resume():
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    g = r.out_dir / "gold.jsonl"
    g.write_text(g.read_text(encoding="utf-8").replace("단위", "변조", 1), encoding="utf-8")
    with pytest.raises(IntegrityError):
        again(c.run_id)
    assert counts(r.out_dir)[0] == 3


def test_crlf_conversion_of_exam_files_is_not_false_positive():
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    for name in ("exam.jsonl", "gold.jsonl"):
        p = r.out_dir / name
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))  # 편집기/텍스트 모드 변환
    assert again(c.run_id).status == "completed"


def test_tamper_exam_file_blocks_resume():
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    p = r.out_dir / "exam.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
    lines[0], lines[1] = lines[1], lines[0]  # 줄 순서 교체
    p.write_text("".join(lines), encoding="utf-8")
    with pytest.raises(IntegrityError):
        again(c.run_id)


def test_tamper_db_gold_blocks_resume():
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    con = sqlite3.connect(r.out_dir / "state.sqlite")
    con.execute("UPDATE gold_items SET expected_value='x' WHERE qid='Q004'")
    con.commit()
    con.close()
    with pytest.raises(IntegrityError):
        again(c.run_id)


def test_tamper_stored_config_blocks_resume():
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    con = sqlite3.connect(r.out_dir / "state.sqlite")
    stored = json.loads(con.execute("SELECT value FROM meta WHERE key='config'").fetchone()[0])
    stored["seed"] = 999
    con.execute("UPDATE meta SET value=? WHERE key='config'", (json.dumps(stored),))
    con.commit()
    con.close()
    with pytest.raises(IntegrityError):
        again(c.run_id)


@pytest.mark.parametrize(
    "sql,code",
    [
        ("DELETE FROM responses WHERE qid='Q001'", "grade_without_response"),
        ("DELETE FROM grades WHERE qid='Q001'", "attempt_without_grade"),
        ("UPDATE grades SET outcome='WRONG' WHERE qid='Q001'", "item_digest_mismatch"),
        ("UPDATE responses SET answer='x' WHERE qid='Q001'", "item_digest_mismatch"),
    ],
)
def test_resume_blocked_when_recorded_results_were_altered(sql, code):
    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    con = sqlite3.connect(r.out_dir / "state.sqlite")
    con.execute("PRAGMA foreign_keys=OFF")
    con.execute(sql)
    con.commit()
    con.close()
    with pytest.raises(IntegrityError, match=code):
        again(c.run_id)


def test_code_change_blocks_resume_unless_explicitly_allowed(monkeypatch):
    c = cfg()
    r = run(c, StopConditions(stop_after=4))
    real = eng.current_code

    def changed():
        d = real()
        d["fingerprint"] = "f" * 64
        d["files"] = {**d["files"], "engine.py": "0" * 64}
        return d

    monkeypatch.setattr(eng, "current_code", changed)
    with pytest.raises(CodeChangeError, match="fingerprint"):
        again(c.run_id)
    assert counts(r.out_dir)[0] == 4  # 차단 시 아무것도 처리하지 않음
    r2 = again(c.run_id, allow_code_change="리뷰 반영: 문구 수정만")
    assert r2.status == "completed"
    s = Store(r.out_dir)
    hist = s.get_meta("code_history")
    assert [h["from_completed"] for h in hist] == [0, 4] and hist[1]["reason"].startswith("리뷰")
    assert s.get_meta("mixed_code_versions") is True
    s.close()
    man = json.loads((r.out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert man["code"]["mixed_code_versions"] is True
    assert "섞임" in (r.out_dir / "report.md").read_text(encoding="utf-8")


def test_generator_version_mismatch_blocks_resume(monkeypatch):
    from brag.evaluate.lab import storage

    c = cfg()
    r = run(c, StopConditions(stop_after=3))
    monkeypatch.setattr(storage, "EXAM_GENERATOR_VERSION", "synthetic-99")
    with pytest.raises(IntegrityError, match="버전"):
        again(c.run_id)
    assert counts(r.out_dir)[0] == 3


def test_manifest_records_code_and_reproducibility_fields():
    r = run(cfg(repeat=3))
    m = json.loads((r.out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert len(m["git"]["sha"] or "x" * 40) == 40 or m["git"]["sha"] is None
    assert {"dirty", "dirty_tracked_paths", "dirty_untracked_paths"} <= set(m["git"]) or m["git"][
        "dirty"
    ] is None
    code = m["code"]
    assert (
        len(code["fingerprint"]) == 64
        and "engine.py" in code["files"]
        and "adapters/mock.py" in code["files"]
    )
    assert all(len(v) == 64 for v in code["files"].values())
    assert m["versions"] == {
        "lab": m["lab_version"],
        "exam_generator": "synthetic-2",
        "grader": "grader-2",
        "adapter": "mock-3",
        "adapter_input": "adapter-input-2",
    }
    assert m["batch_id"].startswith("batch-") and [x["round"] for x in m["rounds"]] == [0, 1, 2]
    assert len(m["results_digest"]) == 64 and m["code"]["mixed_code_versions"] is False


def test_checkpoint_mismatch_repaired_on_resume():
    c = cfg()
    r = run(c, StopConditions(stop_after=4))
    cp = r.out_dir / "checkpoint.json"
    d = json.loads(cp.read_text(encoding="utf-8"))
    d["completed"] = 1
    cp.write_text(json.dumps(d), encoding="utf-8")
    msgs = []
    r2 = again(c.run_id, emit=msgs.append)
    assert any("SQLite 기준" in m for m in msgs) and r2.status == "completed"
    assert counts(r.out_dir)[0] == 30


def test_concurrent_resume_blocked():
    c = cfg()
    r = run(c, StopConditions(stop_after=2))
    with RunLock(r.out_dir / "run.lock"):
        assert run_active(r.out_dir) is True
        with pytest.raises(LockedError):
            again(c.run_id)
    assert run_active(r.out_dir) is False


def test_existing_run_not_overwritten():
    c = cfg()
    run(c, StopConditions(stop_after=2))
    with pytest.raises(ConfigError, match="resume"):
        run(c)
    assert counts(BASE["dir"] / c.run_id)[0] == 2


def test_failed_start_leaves_no_partial_directory(monkeypatch):
    monkeypatch.setattr(eng, "_load", lambda cfg_: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        run(cfg("half"))
    assert not (BASE["dir"] / "half").exists()


def test_unsupported_mode_never_runs():
    with pytest.raises(ConfigError):
        run(cfg(mode=Mode.REGRESSION))
    assert not (BASE["dir"] / "t1").exists()


def test_spy_adapter_receives_only_public_fields():
    seen = []

    class Spy(Flaky):
        def answer(self, q, attempt):
            seen.append(q)
            return super().answer(q, attempt)

    run(cfg(), adapter=Spy("ok"))
    from brag.evaluate.lab.contracts import PublicQuestion

    assert seen and all(type(q) is PublicQuestion for q in seen)
    assert all(not hasattr(q, "expected_value") and not hasattr(q, "key_facts") for q in seen)
    assert all(not hasattr(q, "gold_evidence") and not hasattr(q, "answerable") for q in seen)


def test_zero_profile_is_all_zero():
    assert cfg().mock == ZERO and sum(vars(ZERO).values()) == 0
