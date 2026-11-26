import json
import sqlite3

import pytest
from lab_helpers import cfg, no_network  # noqa: F401

from brag.evaluate.lab.contracts import AdapterResponse, ErrorType, Grade, Outcome
from brag.evaluate.lab.exam import build_exam
from brag.evaluate.lab.fingerprint import current_code
from brag.evaluate.lab.storage import (
    IntegrityError,
    LockedError,
    RunLock,
    Store,
    reconcile_checkpoint,
    verify_integrity,
    write_checkpoint,
)


def make_store(tmp_path, **kw):
    c = cfg(**kw)
    out = tmp_path / c.run_id
    out.mkdir()
    ex, gd = build_exam(c, 0)
    s = Store(out)
    s.init_exam(c, {0: ex}, {0: gd}, {"sha": None, "dirty": None}, current_code(), "mock-2", None)
    s.set_meta("status", "running")  # 엔진이 실행 시작 시 설정하는 상태
    return c, s, ex


def grade(qid, outcome=Outcome.CORRECT, et=None):
    return Grade(qid, 0, outcome, et, "answered", True, 2, 2, True, "")


OK = [{"attempt": 0, "status": "ok", "synthetic_tokens": 5}]


def put(s, ex, i=0, answer="a"):
    s.record_item(0, ex[i].qid, OK, AdapterResponse(answer=answer), grade(ex[i].qid))


def test_item_saved_atomically_and_duplicates_rejected(tmp_path):
    _, s, ex = make_store(tmp_path)
    put(s, ex)
    assert s.done_keys() == {(0, ex[0].qid)}
    with pytest.raises(sqlite3.IntegrityError):
        put(s, ex, answer="b")
    assert s.totals()["attempts"] == 1  # 중복 시도는 전체 롤백
    assert s.conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 1


def test_failed_transaction_leaves_consistent_state(tmp_path):
    _, s, ex = make_store(tmp_path)
    bad = Grade(ex[1].qid, 0, Outcome.CORRECT, None, "answered", True, 0, 0, None, None)
    with pytest.raises(KeyError):
        s.record_item(0, ex[1].qid, [{"status": "ok"}], AdapterResponse(), bad)
    assert s.done_keys() == set() and s.totals()["attempts"] == 0
    assert s.conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 0


def test_failure_attempts_preserved(tmp_path):
    _, s, ex = make_store(tmp_path)
    att = [
        {"attempt": 0, "status": "transient_error", "error": "e"},
        {"attempt": 1, "status": "timeout", "error": "t"},
    ]
    g = Grade(ex[0].qid, 0, Outcome.TIMEOUT, ErrorType.TIMEOUT, "none", None, 0, 2, None, "")
    s.record_item(0, ex[0].qid, att, None, g)
    rows = s.conn.execute("SELECT status FROM attempts ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["transient_error", "timeout"]
    assert s.counts()["TIMEOUT"] == 1


def test_schema_constraints_reject_garbage(tmp_path):
    _, s, ex = make_store(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):  # CHECK: outcome 값
        s.conn.execute(
            "INSERT INTO grades VALUES(0,?, 'MAYBE',NULL,'x',NULL,0,0,NULL,'','d','t')",
            (ex[0].qid,),
        )
    with pytest.raises(sqlite3.IntegrityError):  # FOREIGN KEY: 없는 문항
        s.conn.execute(
            "INSERT INTO grades VALUES(0,'Q999','CORRECT',NULL,'x',NULL,0,0,NULL,'','d','t')"
        )
    with pytest.raises(sqlite3.IntegrityError):  # CHECK: attempt 상태
        s.conn.execute(
            "INSERT INTO attempts(round,qid,attempt,status,real_api_calls,real_input_tokens,"
            "real_output_tokens,synthetic_tokens,ts) VALUES(0,?,0,'weird',0,0,0,0,'t')",
            (ex[0].qid,),
        )


def test_concurrent_lock_blocked(tmp_path):
    p = tmp_path / "run.lock"
    a, b = RunLock(p), RunLock(p)
    a.acquire()
    with pytest.raises(LockedError):
        b.acquire()
    a.release()
    b.acquire()
    b.release()


def test_checkpoint_mismatch_recovered_from_sqlite(tmp_path):
    _, s, ex = make_store(tmp_path)
    put(s, ex)
    write_checkpoint(s, "running")
    cp = s.out_dir / "checkpoint.json"
    d = json.loads(cp.read_text(encoding="utf-8"))
    d["completed"] = 99
    cp.write_text(json.dumps(d), encoding="utf-8")
    msg = reconcile_checkpoint(s)
    assert msg and "SQLite 기준" in msg and len(s.done_keys()) == 1
    q = "SELECT COUNT(*) FROM events WHERE kind='checkpoint_repaired'"
    assert s.conn.execute(q).fetchone()[0] == 1


def test_lagging_checkpoint_is_not_tampering(tmp_path):
    """커밋 직후 강제 종료로 checkpoint 가 뒤처진 상태는 무결성 오류가 아니다."""
    c, s, ex = make_store(tmp_path)
    put(s, ex)
    put(s, ex, 1)
    write_checkpoint(s, "running")
    cp = s.out_dir / "checkpoint.json"
    d = json.loads(cp.read_text(encoding="utf-8"))
    d["completed"] = 1
    cp.write_text(json.dumps(d), encoding="utf-8")
    verify_integrity(s, c)  # 통과해야 함
    assert reconcile_checkpoint(s) is not None


def test_integrity_detects_db_and_config_tamper(tmp_path):
    c, s, ex = make_store(tmp_path)
    verify_integrity(s, c)
    with pytest.raises(IntegrityError):
        verify_integrity(s, cfg(seed=99))
    s.conn.execute("UPDATE gold_items SET expected_value='변조' WHERE qid=?", (ex[0].qid,))
    with pytest.raises(IntegrityError):
        verify_integrity(s, c)


@pytest.mark.parametrize(
    "sql,code",
    [
        ("DELETE FROM responses WHERE qid='{q}'", "grade_without_response"),
        ("DELETE FROM grades WHERE qid='{q}'", "attempt_without_grade"),
        (
            "UPDATE grades SET outcome='WRONG', error_type='wrong_answer' WHERE qid='{q}'",
            "item_digest_mismatch",
        ),
        ("UPDATE responses SET answer='바꿈' WHERE qid='{q}'", "item_digest_mismatch"),
        ("UPDATE responses SET citations='[1]' WHERE qid='{q}'", "item_digest_mismatch"),
        ("UPDATE attempts SET status='timeout' WHERE qid='{q}'", "attempt_outcome_mismatch"),
        ("DELETE FROM attempts WHERE qid='{q}'", "grade_without_attempt"),
        ("UPDATE grades SET digest='0' WHERE qid='{q}'", "item_digest_mismatch"),
        ("UPDATE grades SET note='x' WHERE qid='{q}'", "item_digest_mismatch"),
    ],
)
def test_record_tampering_is_detected(tmp_path, sql, code):
    c, s, ex = make_store(tmp_path)
    put(s, ex)
    put(s, ex, 1)
    s.conn.execute("PRAGMA foreign_keys=OFF")
    s.conn.execute(sql.format(q=ex[0].qid))
    with pytest.raises(IntegrityError, match=code):
        verify_integrity(s, c)


def test_status_and_count_inconsistency_detected(tmp_path):
    c, s, ex = make_store(tmp_path)
    put(s, ex)
    s.set_meta("status", "completed")  # 30문항 중 1건만 있는데 완료로 표시
    with pytest.raises(IntegrityError, match="completed_status_but_incomplete"):
        verify_integrity(s, c)
    s.set_meta("status", "created")
    with pytest.raises(IntegrityError, match="created_status_but_has_grades"):
        verify_integrity(s, c)


def test_duplicate_item_rows_blocked_by_primary_key(tmp_path):
    _, s, ex = make_store(tmp_path)
    put(s, ex)
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("INSERT INTO responses VALUES(0,?, 'x',0,'[]',1,'t')", (ex[0].qid,))


def test_failure_with_response_is_inconsistent(tmp_path):
    c, s, ex = make_store(tmp_path)
    g = Grade(ex[0].qid, 0, Outcome.ERROR, ErrorType.EXECUTION_ERROR, "none", None, 0, 2, None, "x")
    att = [{"attempt": 0, "status": "unexpected_error", "error": "E"}]
    s.record_item(0, ex[0].qid, att, None, g)
    verify_integrity(s, c)
    s.conn.execute("INSERT INTO responses VALUES(0,?, 'x',0,'[]',1,'t')", (ex[0].qid,))
    with pytest.raises(IntegrityError, match="failure_with_response"):
        verify_integrity(s, c)


def test_results_digest_changes_with_any_result(tmp_path):
    _, s, ex = make_store(tmp_path)
    d0 = s.results_digest()
    put(s, ex)
    d1 = s.results_digest()
    put(s, ex, 1)
    assert len({d0, d1, s.results_digest()}) == 3


def test_legacy_schema_is_refused(tmp_path):
    out = tmp_path / "old"
    out.mkdir()
    con = sqlite3.connect(out / "state.sqlite")
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.commit()
    con.close()
    with pytest.raises(IntegrityError, match="legacy_schema"):
        Store(out)


def test_read_snapshot_is_consistent_during_concurrent_write(tmp_path):
    _, s, ex = make_store(tmp_path)
    put(s, ex)
    other = Store(s.out_dir)
    try:
        with s.read_snapshot():
            n1 = len(s.done_keys())
            put(other, ex, 1)  # 다른 연결이 스냅샷 도중 커밋
            n2 = len(s.done_keys())
        assert n1 == n2 == 1 and len(s.done_keys()) == 2
    finally:
        other.close()
