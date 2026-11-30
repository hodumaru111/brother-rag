"""SQLite 원본 저장소(문항 단위 트랜잭션), 체크포인트, 동시 실행 잠금, 무결성 검증.

스키마 v2 (하드닝): CHECK/FOREIGN KEY 제약, 문항별 결과 digest, 논리 정합성 검증, 읽기 스냅샷.
실패·타임아웃 시도는 `attempts` 에 영구 보존된다(삭제·덮어쓰기 API 없음).

무결성 한계: SHA-256·digest 는 우발적 손상과 부분 변조를 탐지한다. 같은 저장소의 데이터와
해시를 함께 고칠 수 있는 공격자는 막지 못한다(외부 신뢰 기준·서명이 필요).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .config import LabConfig
from .contracts import (
    ADAPTER_INPUT_VERSION,
    EXAM_GENERATOR_VERSION,
    GRADER_VERSION,
    LAB_VERSION,
    SCHEMA_VERSION,
    AdapterResponse,
    ExamItem,
    GoldItem,
    Grade,
    Outcome,
)
from .exam import exam_jsonl, gold_jsonl, round_seed, sha256_file_text, sha256_text

ATTEMPT_STATUSES = (
    "ok",
    "transient_error",
    "permanent_error",
    "timeout",
    "unexpected_error",
    "invalid_response",
    "grading_error",
)


def _quoted(xs) -> str:
    return ",".join(f"'{x}'" for x in xs)


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exam_items(
  round INTEGER NOT NULL, qid TEXT NOT NULL, seq INTEGER NOT NULL, question TEXT NOT NULL,
  category TEXT NOT NULL, difficulty TEXT NOT NULL, norm_hash TEXT NOT NULL,
  PRIMARY KEY(round, qid));
CREATE TABLE IF NOT EXISTS gold_items(
  round INTEGER NOT NULL, qid TEXT NOT NULL, answerable INTEGER NOT NULL CHECK(answerable IN (0,1)),
  expected_value TEXT, key_facts TEXT NOT NULL, gold_evidence TEXT NOT NULL,
  PRIMARY KEY(round, qid), FOREIGN KEY(round, qid) REFERENCES exam_items(round, qid));
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, round INTEGER NOT NULL, qid TEXT NOT NULL,
  attempt INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ({_quoted(ATTEMPT_STATUSES)})),
  error TEXT, real_api_calls INTEGER NOT NULL, real_input_tokens INTEGER NOT NULL,
  real_output_tokens INTEGER NOT NULL, synthetic_tokens INTEGER NOT NULL, ts TEXT NOT NULL,
  UNIQUE(round, qid, attempt), FOREIGN KEY(round, qid) REFERENCES exam_items(round, qid));
CREATE TABLE IF NOT EXISTS responses(
  round INTEGER NOT NULL, qid TEXT NOT NULL, answer TEXT NOT NULL, refused INTEGER NOT NULL,
  citations TEXT NOT NULL, attempts INTEGER NOT NULL, ts TEXT NOT NULL,
  PRIMARY KEY(round, qid), FOREIGN KEY(round, qid) REFERENCES exam_items(round, qid));
CREATE TABLE IF NOT EXISTS grades(
  round INTEGER NOT NULL, qid TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ({_quoted([o.value for o in Outcome])})),
  error_type TEXT, behavior TEXT NOT NULL, value_match INTEGER, facts_covered INTEGER NOT NULL,
  facts_total INTEGER NOT NULL, evidence_ok INTEGER, note TEXT, digest TEXT NOT NULL,
  ts TEXT NOT NULL,
  PRIMARY KEY(round, qid), FOREIGN KEY(round, qid) REFERENCES exam_items(round, qid));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
"""
FAILURE = (Outcome.ERROR.value, Outcome.TIMEOUT.value)


class IntegrityError(Exception):
    """시험지·정답·설정·기록 변조 또는 불일치: 재개 차단."""


class LegacyRunError(IntegrityError):
    """이전 버전(schema v1) run: 이 코드로 열지 않는다(원본 산출물은 읽기만, 수정 없음)."""


class LockedError(Exception):
    """같은 실행이 이미 동작 중."""


def _legacy_probe(path: Path) -> bool:
    """읽기 전용·immutable 로 열어 meta.schema_version 유무만 확인한다(파일을 만들거나 수정하지 않음).

    WAL 에 아직 체크포인트되지 않은 v2 run 을 legacy 로 오판하지 않도록, 비어 있지 않은 -wal 파일이
    있으면 legacy 로 단정하지 않는다(이 경우 정상 경로의 get_meta 검사가 최종 판단).
    """
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    except sqlite3.Error:
        return False
    try:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone():
            return False
        if con.execute("SELECT 1 FROM meta WHERE key='schema_version'").fetchone():
            return False
    except sqlite3.Error:
        return False
    finally:
        con.close()
    wal = path.with_name(path.name + "-wal")
    return not (wal.exists() and wal.stat().st_size > 0)


def is_legacy_run(out_dir: Path) -> bool:
    """잠금 파일 등 어떤 부수 파일도 만들기 전에 legacy 여부를 판단한다."""
    p = out_dir / "state.sqlite"
    return p.exists() and _legacy_probe(p)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RunLock:
    """OS 파일 잠금. 프로세스가 죽으면 OS 가 해제하므로 낡은 잠금이 남지 않는다."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def acquire(self) -> None:
        self._fh = open(self.path, "a+b")  # noqa: SIM115
        try:
            self._fh.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            self._fh.close()
            self._fh = None
            raise LockedError(
                f"이미 실행 중입니다: {self.path.parent.name}/{self.path.name}"
            ) from e

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._fh.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *a):
        self.release()


def _canon(d: object) -> str:
    return json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def item_digest(
    round_index: int,
    qid: str,
    resp: dict | None,
    grade: dict,
    attempts: list[tuple[int, str, str | None]],
) -> str:
    """문항별 결과 digest: 응답·채점·시도 이력(상태/오류코드)을 정규 직렬화해 SHA-256."""
    body = {
        "round": round_index,
        "qid": qid,
        "response": resp,
        "grade": grade,
        "attempts": attempts,
    }
    return hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()


def _grade_dict(g: Grade) -> dict:
    return {
        "outcome": g.outcome.value,
        "error_type": g.error_type.value if g.error_type else None,
        "behavior": g.behavior,
        "value_match": None if g.value_match is None else int(g.value_match),
        "facts_covered": g.facts_covered,
        "facts_total": g.facts_total,
        "evidence_ok": None if g.evidence_ok is None else int(g.evidence_ok),
        "note": g.note or "",
    }


class Store:
    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.path = out_dir / "state.sqlite"
        if self.path.exists() and _legacy_probe(self.path):
            raise LegacyRunError("legacy_schema: 이전 버전(schema v1) run 은 이 코드로 열 수 없음")
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        has_meta = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if has_meta and self.get_meta("schema_version") is None:
            self.conn.close()
            raise LegacyRunError("legacy_schema: 이전 버전(schema v1) run 은 이 코드로 열 수 없음")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def read_snapshot(self):
        """일관된 읽기 스냅샷(WAL): 블록 안의 모든 SELECT 가 같은 시점을 본다."""
        self.conn.execute("BEGIN")
        try:
            yield
        finally:
            self.conn.execute("COMMIT")

    # ── meta ──
    def set_meta(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def get_meta(self, key: str, default=None):
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def event(self, kind: str, detail: str = "") -> None:
        self.conn.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)", (now(), kind, detail))

    # ── 시험지 ──
    def init_exam(
        self,
        cfg: LabConfig,
        exams: dict[int, list[ExamItem]],
        golds: dict[int, list[GoldItem]],
        git: dict,
        code: dict,
        adapter_version: str,
        max_consecutive_errors: int | None,
    ) -> None:
        exam_text, gold_text = exam_jsonl(exams), gold_jsonl(golds)
        cfg_hash = cfg.sha256()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            for r, items in exams.items():
                for seq, it in enumerate(items, 1):
                    self.conn.execute(
                        "INSERT INTO exam_items VALUES(?,?,?,?,?,?,?)",
                        (r, it.qid, seq, it.question, it.category, it.difficulty, it.norm_hash),
                    )
            for r, gs in golds.items():
                for g in gs:
                    self.conn.execute(
                        "INSERT INTO gold_items VALUES(?,?,?,?,?,?)",
                        (
                            r,
                            g.qid,
                            int(g.answerable),
                            g.expected_value,
                            json.dumps(list(g.key_facts), ensure_ascii=False),
                            json.dumps(list(g.gold_evidence), ensure_ascii=False),
                        ),
                    )
            self.set_meta("schema_version", SCHEMA_VERSION)
            self.set_meta("config", cfg.to_json())
            self.set_meta("config_sha256", cfg_hash)
            self.set_meta("exam_sha256", sha256_text(exam_text))
            self.set_meta("gold_sha256", sha256_text(gold_text))
            self.set_meta(
                "rounds",
                [
                    {
                        "round": r,
                        "seed": round_seed(cfg, r),
                        "exam_sha256": sha256_text(exam_jsonl({r: exams[r]})),
                    }
                    for r in sorted(exams)
                ],
            )
            self.set_meta("batch_id", "batch-" + cfg_hash[:12])
            self.set_meta(
                "versions",
                {
                    "lab": LAB_VERSION,
                    "exam_generator": EXAM_GENERATOR_VERSION,
                    "grader": GRADER_VERSION,
                    "adapter": adapter_version,
                    "adapter_input": ADAPTER_INPUT_VERSION,
                },
            )
            self.set_meta("code", code)
            self.set_meta(
                "code_history",
                [{"fingerprint": code["fingerprint"], "from_completed": 0, "reason": "initial"}],
            )
            self.set_meta("stop_policy", {"max_consecutive_errors": max_consecutive_errors})
            self.set_meta("created_at", now())
            self.set_meta("status", "created")
            self.set_meta("resume_count", 0)
            self.set_meta("git", git)
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def load_exam(self) -> tuple[dict[int, list[ExamItem]], dict[int, list[GoldItem]]]:
        exams: dict[int, list[ExamItem]] = {}
        golds: dict[int, list[GoldItem]] = {}
        order = {}
        for r in self.conn.execute("SELECT * FROM exam_items ORDER BY round, seq"):
            exams.setdefault(r["round"], []).append(
                ExamItem(r["qid"], r["question"], r["category"], r["difficulty"], r["norm_hash"])
            )
            order[(r["round"], r["qid"])] = r["seq"]
        for r in self.conn.execute("SELECT * FROM gold_items"):
            golds.setdefault(r["round"], []).append(
                GoldItem(
                    r["qid"],
                    bool(r["answerable"]),
                    r["expected_value"],
                    tuple(json.loads(r["key_facts"])),
                    tuple(json.loads(r["gold_evidence"])),
                )
            )
        for r in golds:
            golds[r].sort(key=lambda g, r=r: order[(r, g.qid)])
        return exams, golds

    # ── 문항 단위 저장 ──
    def done_keys(self) -> set[tuple[int, str]]:
        return {(r["round"], r["qid"]) for r in self.conn.execute("SELECT round,qid FROM grades")}

    def record_item(
        self,
        round_index: int,
        qid: str,
        attempts: list[dict],
        resp: AdapterResponse | None,
        grade: Grade,
    ) -> None:
        """시도 기록·응답·채점·digest 를 하나의 트랜잭션으로 저장. 중복이면 전체 롤백."""
        rd = (
            None
            if resp is None
            else {
                "answer": resp.answer,
                "refused": int(resp.refused),
                "citations": list(resp.citations),
            }
        )
        digest = item_digest(
            round_index,
            qid,
            rd,
            _grade_dict(grade),
            [(a["attempt"], a["status"], a.get("error")) for a in attempts],
        )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            t = now()
            for a in attempts:
                self.conn.execute(
                    "INSERT INTO attempts(round,qid,attempt,status,error,real_api_calls,"
                    "real_input_tokens,real_output_tokens,synthetic_tokens,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        round_index,
                        qid,
                        a["attempt"],
                        a["status"],
                        a.get("error"),
                        a.get("real_api_calls", 0),
                        a.get("real_input_tokens", 0),
                        a.get("real_output_tokens", 0),
                        a.get("synthetic_tokens", 0),
                        t,
                    ),
                )
            if resp is not None:
                self.conn.execute(
                    "INSERT INTO responses VALUES(?,?,?,?,?,?,?)",
                    (
                        round_index,
                        qid,
                        resp.answer,
                        int(resp.refused),
                        json.dumps(resp.citations, ensure_ascii=False),
                        len(attempts),
                        t,
                    ),
                )
            gd = _grade_dict(grade)
            self.conn.execute(
                "INSERT INTO grades VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    round_index,
                    qid,
                    gd["outcome"],
                    gd["error_type"],
                    gd["behavior"],
                    gd["value_match"],
                    gd["facts_covered"],
                    gd["facts_total"],
                    gd["evidence_ok"],
                    grade.note,
                    digest,
                    t,
                ),
            )
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def counts(self) -> dict[str, int]:
        c = {o.value: 0 for o in Outcome}
        for r in self.conn.execute("SELECT outcome, COUNT(*) n FROM grades GROUP BY outcome"):
            c[r["outcome"]] = r["n"]
        return c

    def total_planned(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM exam_items").fetchone()[0]

    def totals(self) -> dict[str, int]:
        r = self.conn.execute(
            "SELECT COALESCE(SUM(real_api_calls),0) a, COALESCE(SUM(real_input_tokens),0) i,"
            " COALESCE(SUM(real_output_tokens),0) o, COALESCE(SUM(synthetic_tokens),0) s,"
            " COUNT(*) n FROM attempts"
        ).fetchone()
        return {
            "real_api_calls": r["a"],
            "real_input_tokens": r["i"],
            "real_output_tokens": r["o"],
            "synthetic_tokens": r["s"],
            "attempts": r["n"],
        }

    def trailing_failures(self) -> int:
        """처리 순서(라운드·seq) 끝에서부터 연속된 ERROR/TIMEOUT 수(재개 시 연속 오류 카운터 승계)."""
        n = 0
        q = (
            "SELECT g.outcome FROM grades g JOIN exam_items e ON e.round=g.round AND e.qid=g.qid "
            "ORDER BY g.round DESC, e.seq DESC"
        )
        for r in self.conn.execute(q):
            if r["outcome"] in FAILURE:
                n += 1
            else:
                break
        return n

    def results_digest(self) -> str:
        h = hashlib.sha256()
        for r in self.conn.execute(
            "SELECT g.round, g.qid, g.digest FROM grades g JOIN exam_items e "
            "ON e.round=g.round AND e.qid=g.qid ORDER BY g.round, e.seq"
        ):
            h.update(f"{r['round']}:{r['qid']}:{r['digest']}\n".encode())
        return h.hexdigest()


def write_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding=encoding, newline="")
    for i in range(10):  # Windows: 다른 프로세스가 대상 파일을 읽는 순간의 공유 위반은 짧게 재시도
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.02)


def write_checkpoint(store: Store, status: str) -> dict:
    done = sorted(store.done_keys())
    cp = {
        "status": status,
        "completed": len(done),
        "planned": store.total_planned(),
        "last_key": list(done[-1]) if done else None,
        "updated_at": now(),
    }
    write_atomic(store.out_dir / "checkpoint.json", json.dumps(cp, ensure_ascii=False, indent=2))
    return cp


def reconcile_checkpoint(store: Store) -> str | None:
    """체크포인트와 SQLite 가 다르면 SQLite 를 기준으로 복구한다(커밋 직후 강제 종료의 정상 지연)."""
    p = store.out_dir / "checkpoint.json"
    actual = len(store.done_keys())
    try:
        recorded = json.loads(p.read_text(encoding="utf-8")).get("completed")
    except (OSError, ValueError):
        recorded = None
    if recorded != actual:
        msg = f"checkpoint={recorded} sqlite={actual}: SQLite 기준으로 복구"
        store.event("checkpoint_repaired", msg)
        return msg
    return None


def _rows(store: Store, sql: str) -> list[sqlite3.Row]:
    return store.conn.execute(sql).fetchall()


def verify_records(store: Store) -> None:
    """저장된 실행 기록의 논리 정합성. 설명할 수 없는 불일치는 IntegrityError(고정 코드)."""
    if store.conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise IntegrityError("db_integrity_check_failed")
    if _rows(store, "PRAGMA foreign_key_check"):
        raise IntegrityError("foreign_key_violation")
    planned = store.total_planned()
    grades = {(r["round"], r["qid"]): r for r in _rows(store, "SELECT * FROM grades")}
    if len(grades) > planned:
        raise IntegrityError("more_grades_than_planned")
    resp = {(r["round"], r["qid"]) for r in _rows(store, "SELECT round,qid FROM responses")}
    att: dict[tuple[int, str], list[tuple[int, str, str | None]]] = {}
    for r in _rows(store, "SELECT * FROM attempts ORDER BY round,qid,attempt"):
        att.setdefault((r["round"], r["qid"]), []).append((r["attempt"], r["status"], r["error"]))
    if set(att) - set(grades):
        raise IntegrityError("attempt_without_grade")
    if resp - set(grades):
        raise IntegrityError("response_without_grade")
    for k, g in grades.items():
        failed = g["outcome"] in FAILURE
        if k not in att:
            raise IntegrityError("grade_without_attempt")
        if failed and k in resp:
            raise IntegrityError("failure_with_response")
        if not failed and k not in resp:
            raise IntegrityError("grade_without_response")
        if failed == (att[k][-1][1] == "ok"):
            raise IntegrityError("attempt_outcome_mismatch")
    rd = {
        (r["round"], r["qid"]): {
            "answer": r["answer"],
            "refused": r["refused"],
            "citations": json.loads(r["citations"]),
        }
        for r in _rows(store, "SELECT * FROM responses")
    }
    for k, g in grades.items():
        gd = {
            "outcome": g["outcome"],
            "error_type": g["error_type"],
            "behavior": g["behavior"],
            "value_match": g["value_match"],
            "facts_covered": g["facts_covered"],
            "facts_total": g["facts_total"],
            "evidence_ok": g["evidence_ok"],
            "note": g["note"] or "",
        }
        if item_digest(k[0], k[1], rd.get(k), gd, att[k]) != g["digest"]:
            raise IntegrityError("item_digest_mismatch")
    status = store.get_meta("status")
    if status == "completed" and len(grades) != planned:
        raise IntegrityError("completed_status_but_incomplete")
    if status == "created" and grades:
        raise IntegrityError("created_status_but_has_grades")


def verify_integrity(store: Store, cfg: LabConfig) -> None:
    """재개 전 검증: 설정·시험지·정답(SQLite 와 산출 파일)·버전·실행 기록 정합성."""
    if store.get_meta("schema_version") != SCHEMA_VERSION:
        raise IntegrityError("legacy_schema")
    if store.get_meta("config_sha256") != cfg.sha256():
        raise IntegrityError("설정 해시 불일치")
    if LabConfig.from_json(store.get_meta("config")).sha256() != store.get_meta("config_sha256"):
        raise IntegrityError("저장된 설정이 변조됨")
    v = store.get_meta("versions") or {}
    if (
        v.get("exam_generator") != EXAM_GENERATOR_VERSION
        or v.get("grader") != GRADER_VERSION
        or v.get("adapter_input") != ADAPTER_INPUT_VERSION
    ):
        raise IntegrityError(
            "시험지 생성기/채점기/Adapter 입력 계약 버전이 run 시작 시점과 다름(다른 버전 결과를 섞지 않음)"
        )
    exams, golds = store.load_exam()
    if sha256_text(exam_jsonl(exams)) != store.get_meta("exam_sha256"):
        raise IntegrityError("시험지 SHA-256 불일치(DB)")
    if sha256_text(gold_jsonl(golds)) != store.get_meta("gold_sha256"):
        raise IntegrityError("정답 SHA-256 불일치(DB)")
    for name, key in (("exam.jsonl", "exam_sha256"), ("gold.jsonl", "gold_sha256")):
        f = store.out_dir / name
        if f.exists() and sha256_file_text(f.read_bytes()) != store.get_meta(key):
            raise IntegrityError(f"{name} 변조 탐지(줄바꿈 CRLF/LF 차이는 무시)")
    verify_records(store)
