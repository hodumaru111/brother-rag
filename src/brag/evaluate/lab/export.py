"""SQLite → 산출물 생성. 원본은 항상 state.sqlite 이며 이 파일들은 파생물이다.

원자적 게시 (D-09)
1. 읽기 스냅샷(한 트랜잭션)에서 모든 데이터를 메모리로 읽는다 → 파일 간 시점 불일치 없음.
2. `export_manifest.json` 을 state=in_progress 로 먼저 게시한다.
3. 모든 파일을 `.export-<generation>/` 에 쓰고 sha256·레코드 수를 계산한다.
4. 파일을 하나씩 `os.replace` 로 게시한 뒤, 마지막에 state=complete manifest 를 게시한다.
여러 파일 전체의 원자성은 보장되지 않으므로 **완료 기준은 `export_manifest.json`(state=complete)과
파일 해시 일치**다. 중단된 export 는 in_progress/해시 불일치로 판별되며 다음 export 가 안전하게 재생성한다.
중단된 실행도 현재까지의 결과를 내보낸다. Mock 점수는 공식 점수와 다른 필드/문구로만 표기한다.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import LabConfig
from .contracts import LAB_VERSION, Outcome
from .exam import exam_jsonl, gold_jsonl, sha256_file_text
from .storage import IntegrityError, LegacyRunError, RunLock, Store, is_legacy_run, write_atomic


def _replace(src, dst):
    """게시용 교체. Windows 에서 소비자가 파일을 읽는 순간의 공유 위반(PermissionError)은 짧게 재시도한다.
    (테스트에서 게시 도중 장애를 주입하기 위한 진입점이기도 하다.)"""
    for i in range(10):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.02)


EXPORT_MANIFEST = "export_manifest.json"
EXPORT_CONTRACT_VERSION = "export-2"
_FROZEN = ("exam.jsonl", "gold.jsonl")
FUTURE_ERROR_TYPES = [
    "model_confusion",
    "model_scope",
    "numeric_unit",
    "table_interpretation",
    "footnote_missing",
    "compound_condition_missing",
    "citation_page",
    "insufficient_evidence",
    "retrieval_failure",
    "generation_failure",
    "unnecessary_refusal",
    "answer_format",
]
CSV_COLS = [
    "round",
    "qid",
    "category",
    "difficulty",
    "outcome",
    "error_type",
    "behavior",
    "facts",
    "evidence_ok",
    "note",
    "question",
    "expected",
    "answer",
]


def _cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # 수식 주입 방지


def _csv(rows: list[dict]) -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLS)
    for r in rows:
        w.writerow([_cell(r.get(c)) for c in CSV_COLS])
    return buf.getvalue()


def collect(store: Store) -> list[dict]:
    q = """SELECT g.*, e.question, e.category, e.difficulty, e.seq, o.expected_value, r.answer
           FROM grades g JOIN exam_items e ON e.round=g.round AND e.qid=g.qid
           JOIN gold_items o ON o.round=g.round AND o.qid=g.qid
           LEFT JOIN responses r ON r.round=g.round AND r.qid=g.qid
           ORDER BY g.round, e.seq"""
    out = []
    for r in store.conn.execute(q):
        d = dict(r)
        d["facts"] = f"{d['facts_covered']}/{d['facts_total']}"
        d["expected"] = d["expected_value"]
        out.append(d)
    return out


def summarize(store: Store, rows: list[dict] | None = None) -> dict:
    cfg = LabConfig.from_json(store.get_meta("config"))
    planned = store.total_planned()
    rows = collect(store) if rows is None else rows
    c = Counter(r["outcome"] for r in rows)
    executed = len(rows)
    graded = c["CORRECT"] + c["PARTIAL"] + c["WRONG"]
    per_round: dict[int, Counter] = defaultdict(Counter)
    by_cat: dict[str, Counter] = defaultdict(Counter)
    by_diff: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        per_round[r["round"]][r["outcome"]] += 1
        by_cat[r["category"]][r["outcome"]] += 1
        by_diff[r["difficulty"]][r["outcome"]] += 1
    rounds = {
        str(k): {
            "executed": sum(v.values()),
            "planned": cfg.questions,
            "correct": v["CORRECT"],
            "mock_accuracy": round(v["CORRECT"] / cfg.questions, 4),
        }
        for k, v in sorted(per_round.items())
    }
    return {
        "planned": planned,
        "executed": executed,
        "graded": graded,
        "not_run": planned - executed,
        "review_required": c["REVIEW_REQUIRED"],
        "error": c["ERROR"],
        "timeout": c["TIMEOUT"],
        "outcomes": {o.value: c[o.value] for o in Outcome},
        # 분모는 항상 '계획 문항 수'. 오류·타임아웃·미실행을 빼지 않는다.
        "mock_accuracy_over_planned": round(c["CORRECT"] / planned, 4) if planned else None,
        "mock_weighted_over_planned": round((c["CORRECT"] + 0.5 * c["PARTIAL"]) / planned, 4)
        if planned
        else None,
        "per_round": rounds,
        "by_category": {k: dict(v) for k, v in sorted(by_cat.items())},
        "by_difficulty": {k: dict(v) for k, v in sorted(by_diff.items())},
        "is_complete": planned == executed,
    }


def error_analysis(store: Store, rows: list[dict]) -> dict:
    by_type: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if r["error_type"]:
            by_type[r["error_type"]].append(f"r{r['round']}:{r['qid']}")
    return {
        "disclaimer": "Mock 응답기에서 관측된 결과 분류입니다. 실제 Brother 문서의 오류 원인 판정이 아닙니다.",
        "observed": {k: {"count": len(v), "items": v} for k, v in sorted(by_type.items())},
        "inferred_causes": "not_assessed",
        "phase3_extension_types": FUTURE_ERROR_TYPES,
        "attempt_failures": [
            {"round": a["round"], "qid": a["qid"], "attempt": a["attempt"], "status": a["status"]}
            for a in store.conn.execute(
                "SELECT round,qid,attempt,status FROM attempts WHERE status!='ok' ORDER BY id"
            )
        ],
    }


def _distribution(store: Store, col: str) -> dict:
    r0 = store.conn.execute("SELECT MIN(round) m FROM exam_items").fetchone()["m"]
    return {
        r[col]: r["n"]
        for r in store.conn.execute(
            f"SELECT {col}, COUNT(*) n FROM exam_items WHERE round=? GROUP BY {col} ORDER BY {col}",
            (r0,),
        )
    }


def manifest(store: Store) -> dict:
    cfg = store.get_meta("config")
    tot = store.totals()
    code = store.get_meta("code") or {}
    return {
        "run_id": cfg["run_id"],
        "batch_id": store.get_meta("batch_id"),
        "status": store.get_meta("status"),
        "stop_reason": store.get_meta("stop_reason"),
        "started_at": store.get_meta("started_at"),
        "ended_at": store.get_meta("ended_at"),
        "resume_count": store.get_meta("resume_count", 0),
        "git": store.get_meta("git"),
        "python": sys.version.split()[0],
        "lab_version": LAB_VERSION,
        "versions": store.get_meta("versions"),
        "code": {
            "fingerprint": code.get("fingerprint"),
            "files": code.get("files"),
            "history": store.get_meta("code_history"),
            "mixed_code_versions": bool(store.get_meta("mixed_code_versions", False)),
        },
        "adapter": cfg["adapter"],
        "mock": cfg["adapter"] == "mock",
        "seed": cfg["seed"],
        "rounds": store.get_meta("rounds"),
        "config": cfg,
        "stop_policy": store.get_meta("stop_policy"),
        "planned_questions": store.total_planned(),
        "difficulty_distribution": _distribution(store, "difficulty"),
        "category_distribution": _distribution(store, "category"),
        "exam_sha256": store.get_meta("exam_sha256"),
        "gold_sha256": store.get_meta("gold_sha256"),
        "config_sha256": store.get_meta("config_sha256"),
        "results_digest": store.results_digest(),
        "real_usage": {  # 실제 호출·토큰. Mock 은 항상 0
            "api_calls": tot["real_api_calls"],
            "input_tokens": tot["real_input_tokens"],
            "output_tokens": tot["real_output_tokens"],
        },
        "synthetic_usage": {  # Mock 추정값(실제 사용량 아님)
            "tokens_estimated": tot["synthetic_tokens"],
            "attempts": tot["attempts"],
        },
        "token_budget": {"value": cfg["token_budget"], "enforced": False},
    }


def report_md(man: dict, summ: dict) -> str:
    o = summ["outcomes"]
    lines = [
        f"# Evaluation Lab 보고서 — {man['run_id']}",
        "",
        "> **Mock 평가 결과입니다.** 공식 Answer/Evidence Accuracy·Composite 점수 및 실제 RAG 성능과 무관합니다.",
        "",
        f"- 상태: **{man['status']}**" + (f" ({man['stop_reason']})" if man["stop_reason"] else ""),
        f"- Seed {man['seed']}, 라운드 {man['config']['repeat']}, 재개 {man['resume_count']}회, "
        f"Lab {man['lab_version']}, Adapter {man['adapter']} (Mock={man['mock']})",
        f"- 코드 fingerprint `{(man['code']['fingerprint'] or '')[:12]}…`"
        + (
            " — **서로 다른 코드 버전 결과가 섞임(허용 사유 기록)**"
            if man["code"]["mixed_code_versions"]
            else ""
        ),
        f"- 실제 API 호출 {man['real_usage']['api_calls']}회 / 실제 토큰 "
        f"{man['real_usage']['input_tokens']}+{man['real_usage']['output_tokens']} "
        f"(합성 추정 토큰 {man['synthetic_usage']['tokens_estimated']}, 실제 아님)",
        f"- 시험지 `{man['exam_sha256'][:12]}…` 정답 `{man['gold_sha256'][:12]}…` "
        f"결과 digest `{man['results_digest'][:12]}…`",
        "",
        "## 문항 집계",
        f"계획 {summ['planned']} = 실행 {summ['executed']} + 미실행 {summ['not_run']}. "
        f"채점 완료 {summ['graded']}, 검수 필요 {summ['review_required']}, "
        f"오류 {summ['error']}, 타임아웃 {summ['timeout']}.",
        "",
        "| 결과 | 건수 |",
        "|---|---:|",
        *[f"| {k} | {v} |" for k, v in o.items()],
        "",
        f"Mock 정확도(분모=계획 문항): {summ['mock_accuracy_over_planned']}, "
        f"부분점수 0.5 반영: {summ['mock_weighted_over_planned']}",
        "",
        "## 라운드별",
        "| 라운드 | 실행/계획 | CORRECT | Mock 정확도 |",
        "|---|---|---:|---:|",
        *[
            f"| {k} | {v['executed']}/{v['planned']} | {v['correct']} | {v['mock_accuracy']} |"
            for k, v in summ["per_round"].items()
        ],
    ]
    return "\n".join(lines) + "\n"


def _records(name: str, data: bytes) -> int | None:
    if name.endswith(".jsonl"):
        return data.count(b"\n")
    if name.endswith(".csv"):
        return max(data.count(b"\r\n") - 1, 0)
    return None


def _snapshot(store: Store) -> dict:
    """읽기 스냅샷 한 번으로 모든 산출물 원천 데이터를 읽는다."""
    with store.read_snapshot():
        exams, golds = store.load_exam()
        rows = collect(store)
        summ = summarize(store, rows)
        man = manifest(store)
        ea = error_analysis(store, rows)
        atts = [dict(a) for a in store.conn.execute("SELECT * FROM attempts ORDER BY id")]
        cfg = store.get_meta("config")
        return {
            "exams": exams,
            "golds": golds,
            "rows": rows,
            "summ": summ,
            "man": man,
            "ea": ea,
            "atts": atts,
            "cfg": cfg,
            "exam_hash": store.get_meta("exam_sha256"),
            "gold_hash": store.get_meta("gold_sha256"),
        }


def _build(snap: dict) -> dict[str, bytes]:
    rows, cfg = snap["rows"], snap["cfg"]
    j = lambda xs: "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in xs)  # noqa: E731
    resp = [
        {
            "round": r["round"],
            "qid": r["qid"],
            "answer": r["answer"],
            "refused": r["behavior"] == "refused",
        }
        for r in rows
    ]
    keys = ("round", "qid", "outcome", "error_type", "behavior", "value_match",
            "facts_covered", "facts_total", "evidence_ok", "note")  # fmt: skip
    grades = [{k: r[k] for k in keys} for r in rows]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(
        [
            "round",
            "qid",
            "attempt",
            "status",
            "kind",
            "real_api_calls",
            "real_input_tokens",
            "real_output_tokens",
            "synthetic_tokens_estimated",
        ]  # fmt: skip
    )
    kind = "mock" if cfg["adapter"] == "mock" else "real"
    for a in snap["atts"]:
        w.writerow([a["round"], a["qid"], a["attempt"], a["status"], kind, a["real_api_calls"],
                    a["real_input_tokens"], a["real_output_tokens"], a["synthetic_tokens"]])  # fmt: skip
    bom = "utf-8-sig"  # Excel 한글 호환
    return {
        "exam.jsonl": exam_jsonl(snap["exams"]).encode("utf-8"),
        "gold.jsonl": gold_jsonl(snap["golds"]).encode("utf-8"),
        "responses.jsonl": j(resp).encode("utf-8"),
        "grades.jsonl": j(grades).encode("utf-8"),
        "wrong_answers.csv": _csv([r for r in rows if r["outcome"] == "WRONG"]).encode(bom),
        "partial_answers.csv": _csv([r for r in rows if r["outcome"] == "PARTIAL"]).encode(bom),
        "review_required.csv": _csv([r for r in rows if r["outcome"] == "REVIEW_REQUIRED"]).encode(
            bom
        ),
        "error_analysis.json": json.dumps(snap["ea"], ensure_ascii=False, indent=2).encode("utf-8"),
        "token_usage.csv": buf.getvalue().encode(bom),
        "run_manifest.json": json.dumps(snap["man"], ensure_ascii=False, indent=2).encode("utf-8"),
        "report.md": report_md(snap["man"], snap["summ"]).encode("utf-8"),
    }


def _read_manifest(out: Path) -> dict | None:
    try:
        return json.loads((out / EXPORT_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def export_all(out: Path) -> dict:
    if is_legacy_run(out):  # export.lock 등 부수 파일을 만들기 전에 차단
        raise LegacyRunError("legacy_schema")
    with RunLock(out / "export.lock"):  # 동시 export 직렬화(run 잠금과 별개: 실행 중 export 허용)
        store = Store(out)
        try:
            snap = _snapshot(store)
        finally:
            store.close()
        files = _build(snap)
        for name, key in (("exam.jsonl", "exam_hash"), ("gold.jsonl", "gold_hash")):
            if sha256_file_text(files[name]) != snap[key]:
                raise IntegrityError(f"{name}: DB 해시 불일치")
            f = out / name
            if f.exists() and sha256_file_text(f.read_bytes()) != snap[key]:
                raise IntegrityError(f"{name} 변조 탐지: 덮어쓰지 않음")
        for stale in out.glob(".export-*"):  # 중단된 export 의 임시물
            shutil.rmtree(stale, ignore_errors=True)
        gen = (
            datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-" + snap["man"]["results_digest"][:8]
        )
        write_atomic(
            out / EXPORT_MANIFEST,
            json.dumps(
                {
                    "state": "in_progress",
                    "contract_version": EXPORT_CONTRACT_VERSION,
                    "run_id": out.name,
                    "generation": gen,
                    "started_at": _ts(),
                },
                ensure_ascii=False,
            ),
        )
        tmp = out / f".export-{gen}"
        tmp.mkdir()
        info: dict[str, dict] = {}
        for name, data in files.items():
            (tmp / name).write_bytes(data)
            info[name] = {
                "sha256": _digest(name, data),
                "records": _records(name, data),
            }
        for name in files:
            if name in ("exam.jsonl", "gold.jsonl") and (out / name).exists():
                continue  # 시작 시 고정된 파일은 해시 검증만 하고 다시 쓰지 않는다
            _replace(tmp / name, out / name)
        shutil.rmtree(tmp, ignore_errors=True)
        man = snap["man"]
        done = {
            "state": "complete",
            "contract_version": EXPORT_CONTRACT_VERSION,
            "run_id": out.name,
            "generation": gen,
            "completed_at": _ts(),
            "run_status": man["status"],
            "planned": snap["summ"]["planned"],
            "executed": snap["summ"]["executed"],
            "results_digest": man["results_digest"],
            "db_snapshot": {  # 이 export 가 읽은 DB 스냅샷의 식별 정보
                "results_digest": man["results_digest"],
                "status": man["status"],
                "planned": snap["summ"]["planned"],
                "executed": snap["summ"]["executed"],
                "exam_sha256": man["exam_sha256"],
                "gold_sha256": man["gold_sha256"],
                "code_fingerprint": man["code"]["fingerprint"],
            },
            "required_files": sorted(files),
            "files": info,
        }
        done["manifest_sha256"] = _manifest_digest(done)
        write_atomic(out / EXPORT_MANIFEST, json.dumps(done, ensure_ascii=False, indent=2))
        return snap["summ"]


def _ts() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _digest(name: str, data: bytes) -> str:
    """exam/gold 는 줄바꿈 정규화 해시(편집기의 CRLF 변환을 변조로 오탐하지 않음), 나머지는 원본 바이트."""
    return sha256_file_text(data) if name in _FROZEN else hashlib.sha256(data).hexdigest()


def _manifest_digest(m: dict) -> str:
    body = {k: v for k, v in m.items() if k != "manifest_sha256"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class ExportNotConsumable(Exception):
    """검증을 통과하지 못한 Export 는 정상 결과로 소비할 수 없다. state 로 이유를 구분한다."""

    def __init__(
        self, state: str, detail: str = "", generation: str | None = None, file: str | None = None
    ):
        super().__init__(f"{state}: {detail}" if detail else state)
        self.state, self.detail, self.generation, self.file = state, detail, generation, file


@dataclass(frozen=True)
class VerifiedExport:
    """검증에 **사용한 바이트 그대로** 담는다. 소비자는 파일을 다시 열지 말고 `files` 를 써야 한다."""

    manifest: dict
    files: dict[str, bytes]
    freshness: str  # current | stale (최신 DB 와의 비교)

    def jsonl(self, name: str) -> list[dict]:
        return [json.loads(x) for x in self.files[name].decode("utf-8").splitlines() if x.strip()]


def _read_file(p: Path) -> bytes | None:  # 테스트에서 읽기 도중 변경을 주입하기 위한 진입점
    """없으면 None. 그 밖의 OS 오류(예: Windows 에서 게시 교체 순간의 공유 위반)는 '없음'이 아니라 일시 오류."""
    try:
        return p.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ExportNotConsumable(
            "changed", f"읽기 중 일시적 파일 접근 실패({type(e).__name__})"
        ) from e


def _check_once(out: Path) -> tuple[dict, dict[str, bytes]]:
    raw = _read_file(out / EXPORT_MANIFEST)
    if raw is None:
        raise ExportNotConsumable("missing", "export_manifest.json 없음")
    try:
        m = json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise ExportNotConsumable("corrupt", "export_manifest.json 파싱 실패") from e
    gen = m.get("generation")
    if m.get("state") != "complete":
        raise ExportNotConsumable("in_progress", "게시 진행 중이거나 중단된 export", gen)
    if m.get("contract_version") != EXPORT_CONTRACT_VERSION:
        raise ExportNotConsumable(
            "corrupt", f"export 계약 버전 불일치({m.get('contract_version')})", gen
        )
    if m.get("manifest_sha256") != _manifest_digest(m):
        raise ExportNotConsumable("corrupt", "export_manifest 자체 해시 불일치", gen)
    if m.get("run_id") != out.name:
        raise ExportNotConsumable("corrupt", "manifest 의 run_id 가 폴더와 다름", gen)
    required = set(m.get("required_files", []))
    info = m.get("files", {})
    if required != set(info) or not required:
        raise ExportNotConsumable("corrupt", "필수 파일 목록과 파일 항목 불일치", gen)
    files: dict[str, bytes] = {}
    for name in sorted(required):
        data = _read_file(out / name)
        if data is None:
            raise ExportNotConsumable("corrupt", f"파일 누락: {name}", gen, file=name)
        if _digest(name, data) != info[name]["sha256"]:
            raise ExportNotConsumable(
                "corrupt", f"파일 해시 불일치(다른 세대/변조): {name}", gen, file=name
            )
        if _records(name, data) != info[name]["records"]:
            raise ExportNotConsumable("corrupt", f"레코드 수 불일치: {name}", gen, file=name)
        files[name] = data
    rm = json.loads(files["run_manifest.json"].decode("utf-8"))
    if (
        rm.get("results_digest") != m["db_snapshot"]["results_digest"]
        or rm.get("run_id") != m["run_id"]
    ):
        raise ExportNotConsumable("corrupt", "run_manifest 가 다른 세대의 결과를 가리킴", gen)
    if raw != (_read_file(out / EXPORT_MANIFEST) or b""):  # 읽는 동안 새 세대가 게시됨
        raise ExportNotConsumable("changed", "검증 중 export 가 교체됨", gen)
    return m, files


def _freshness(out: Path, m: dict) -> str:
    store = Store(out)
    try:
        with store.read_snapshot():
            digest, status = store.results_digest(), store.get_meta("status")
    finally:
        store.close()
    snap = m["db_snapshot"]
    return "current" if (digest == snap["results_digest"] and status == snap["status"]) else "stale"


def read_verified_export(
    out: Path, require_current: bool = False, retries: int = 5, wait: float = 0.05
) -> VerifiedExport:
    """검증을 통과한 Export 의 바이트를 반환한다. 실패 시 `ExportNotConsumable`(state 구분).

    - 완료 manifest(state=complete, 자체 해시, 계약 버전, run_id), 필수 파일 존재, 파일별 sha256·레코드 수,
      run_manifest 의 결과 digest 가 모두 일치해야 한다. 서로 다른 세대 파일이 섞이면 해시/digest 불일치로 차단.
    - 읽는 도중 새 세대가 게시되면(`changed`/일시적 불일치) 짧게 재시도하고 끝내 일관되지 않으면 실패한다.
    - `require_current=True` 면 최신 DB 보다 오래된 정상 스냅샷(stale)도 거부한다. 기본은 stale 을 표시만 한다.
    한계: 이 함수를 쓰지 않고 개별 파일을 직접 여는 외부 프로그램은 통제할 수 없다. 검증~사용 사이의 변경은
    '검증한 바이트를 그대로 반환'하는 방식으로 막지만, 반환 이후 디스크 파일이 바뀌는 것은 소비자 책임이다.
    """
    last: ExportNotConsumable | None = None
    for _ in range(max(retries, 1)):
        try:
            m, files = _check_once(out)
        except ExportNotConsumable as e:
            last = e
            if e.state in ("missing", "in_progress") and e.state == "missing":
                raise
            time.sleep(wait)  # 게시 중일 수 있으므로 잠시 후 재시도
            continue
        fresh = _freshness(out, m)
        if require_current and fresh != "current":
            raise ExportNotConsumable(
                "stale", "최신 DB 상태보다 오래된 export", m.get("generation")
            )
        return VerifiedExport(m, files, fresh)
    assert last is not None
    raise last


def verify_export(out: Path) -> dict:
    """산출물 세트의 상태: complete | stale | in_progress | corrupt | missing (+ 이유). 소비는 read_verified_export 사용."""
    try:
        ve = read_verified_export(out, retries=1)
    except ExportNotConsumable as e:
        if e.state == "missing":
            return {"state": "missing"}
        d = {"state": "corrupt" if e.state == "changed" else e.state, "generation": e.generation}
        if e.file:
            d["file"] = e.file
        elif e.detail:
            d["detail"] = e.detail
        if e.state == "missing":
            d.pop("generation", None)
        return d
    return {
        "state": "complete" if ve.freshness == "current" else "stale",
        "generation": ve.manifest["generation"],
    }
