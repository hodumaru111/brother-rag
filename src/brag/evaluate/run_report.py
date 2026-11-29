"""[역할 A] 오프라인 평가 실행 결과 리포트 (기존 지표를 읽어 정리만 한다, 새 지표 정의 없음).

    python -m brag.evaluate.report --eval <평가셋> --records <records.jsonl> --grades <grades.jsonl> --out <새 폴더>

- 점수는 전부 `brag.evaluate.metrics.compute_metrics()` 가 계산한다. 유형별·정답형/무근거 집계는 항목을
  나눠 같은 함수를 다시 호출한 것이다. 여기서 지표 정의·분모를 바꾸지 않는다.
- 입력 무결성 문제(qid 중복·평가셋에 없는 qid·run_id 불일치·형식 오류·빈 파일)는 점수를 계산하지 않는다.
  기록 누락은 `metrics.py` 규칙(0점)대로 계산하되 리포트 맨 위에 경고로 표시한다.
- 이 리포트의 수치는 팀 내부 지표이며 대회 공식 점수·순위(Composite 등)가 아니다.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from brag.evaluate.metrics import compute_metrics, final_hits
from brag.io import read_jsonl
from brag.schemas import EvalItem, Grade, RunRecord, Status

TIMEOUT_MS = 60_000  # compute_metrics 의 기본값과 같다
NOTICE = (
    "이 리포트의 수치는 팀 내부 지표(`brag.evaluate.metrics`)이며 대회 공식 점수·순위가 아니다."
)
HIT_SCOPE = (
    "Hit@k·완전 Hit@k·gold 쪽 찾은 정도와 문항별 gold_pages_found/hit_miss는 "
    "final_hits(rec)가 선택한 최종 검색 결과 기준이다. 검색 단계별 성능 비교표가 아니며, "
    "단계별 비교는 B의 검색 실험 로그에서 별도로 확인한다."
)
OUT_FILES = ("report.md", "items.csv", "summary.json")
ERRORS = {Status.RETRIEVAL_ERROR, Status.GENERATION_ERROR}


# ───────────────────────────── 입력 로드·검증 ─────────────────────────────
def _load(path: Path, model: type[BaseModel], label: str, errors: list[str]) -> list[Any]:
    try:
        rows = list(read_jsonl(path))
    except (OSError, ValueError) as exc:
        errors.append(f"{label}: {exc}")
        return []
    if not rows:
        errors.append(f"{label}: 비어 있음 ({path.name})")
    out = []
    for number, row in enumerate(rows, start=1):
        try:
            out.append(model.model_validate(row))
        except ValidationError as exc:
            errors.append(f"{label} {number}번째 레코드 형식 오류: {str(exc).splitlines()[0]}")
    return out


def _dups(qids: list[str]) -> list[str]:
    return sorted({q for q in qids if qids.count(q) > 1})


def check_integrity(
    items: list[EvalItem], records: list[RunRecord], grades: list[Grade] | None
) -> tuple[list[str], dict[str, list[str]]]:
    """(차단 오류, 경고). 차단 오류가 있으면 점수를 계산하지 않는다."""
    errors: list[str] = []
    known = {i.qid for i in items}
    for label, qids in (
        ("평가셋", [i.qid for i in items]),
        ("실행 기록", [r.qid for r in records]),
        ("채점", [g.qid for g in grades or []]),
    ):
        if dup := _dups(qids):
            errors.append(f"{label}에 qid 중복: {dup}")
    for label, qids in (
        ("실행 기록", [r.qid for r in records]),
        ("채점", [g.qid for g in grades or []]),
    ):
        if unknown := sorted(set(qids) - known):
            errors.append(f"{label}에 평가셋에 없는 qid: {unknown}")
    run_ids = {r.run_id for r in records}
    if len(run_ids) > 1:
        errors.append(f"실행 기록에 run_id 가 여러 개 섞임: {sorted(run_ids)}")
    if grades and (bad := sorted({g.run_id for g in grades} - run_ids)) and len(run_ids) == 1:
        errors.append(f"채점 run_id {bad} 가 실행 기록 run_id {sorted(run_ids)} 와 다름")

    rec_by = {r.qid: r for r in records}
    item_by = {i.qid: i for i in items}

    def used(qid: str) -> bool:  # 정답형이면서 실제로 답한(ANSWERED) 문항의 채점만 점수에 쓰인다
        return item_by[qid].answerable and qid in rec_by and rec_by[qid].status == Status.ANSWERED

    warnings = {
        "missing_records": [i.qid for i in items if i.qid not in rec_by],
        "grades_unused": sorted(g.qid for g in grades or [] if g.qid in known and not used(g.qid)),
    }
    return errors, warnings


# ───────────────────────────── 집계 ─────────────────────────────
def _hit_detail(items: list[EvalItem], rec_by: dict[str, RunRecord], k: int) -> dict[str, Any]:
    """최종 검색 결과 기준 보조 분석: 완전 Hit@k(gold 쪽이 2개 이상인 정답형 중 gold 를 모두 찾은 비율)와 찾은 비율 분포."""
    multi = {
        i.qid
        for i in items
        if i.answerable and len({(g.document_id, g.page) for g in i.gold_evidence}) >= 2
    }
    complete = 0
    buckets = {"none": 0, "partial": 0, "all": 0}
    for it in (i for i in items if i.answerable and i.qid in rec_by):
        found, need = _found_pages(it, rec_by[it.qid], k)
        buckets["none" if found == 0 else "all" if found == need else "partial"] += 1
        if it.qid in multi and found == need:
            complete += 1
    return {
        "complete_hit_n_multi_gold": len(multi),
        f"complete_hit@{k}": round(complete / len(multi), 4) if multi else None,
        "gold_found_distribution": buckets,
    }


def _found_pages(it: EvalItem, rec: RunRecord, k: int) -> tuple[int, int]:
    gold = {(g.document_id, g.page) for g in it.gold_evidence}
    top = sorted(final_hits(rec), key=lambda h: h.rank)[:k]
    found = sum(
        1
        for d, p in gold
        if any(h.document_id == d and h.page_start <= p <= h.page_end for h in top)
    )
    return found, len(gold)


def _outcome(rec: RunRecord | None) -> str:
    if rec is None:
        return "missing"
    if rec.status == Status.TIMEOUT or rec.latency_ms > TIMEOUT_MS:
        return "timeout"
    if rec.status in ERRORS:
        return "error"
    return "refused" if rec.status == Status.INSUFFICIENT_EVIDENCE else "answered"


def item_rows(
    items: list[EvalItem], records: list[RunRecord], grades: list[Grade] | None, k: int
) -> list[dict[str, Any]]:
    rec_by = {r.qid: r for r in records}
    grade_by = {g.qid: g for g in grades or []}
    rows = []
    for it in items:
        rec, outcome = rec_by.get(it.qid), _outcome(rec_by.get(it.qid))
        needs_grade = it.answerable and rec is not None and rec.status == Status.ANSWERED
        found, need = (
            _found_pages(it, rec, k) if rec and it.answerable else ("", len(it.gold_evidence))
        )
        flags = []
        if needs_grade and it.qid not in grade_by:
            flags.append("ungraded")
        if it.answerable and rec and rec.status == Status.INSUFFICIENT_EVIDENCE:
            flags.append("false_refusal")
        if not it.answerable and rec and rec.status == Status.ANSWERED:
            flags.append("unsupported_answer")
        if outcome in {"error", "timeout", "missing"}:
            flags.append(outcome)
        if it.answerable and rec and found == 0 and outcome not in {"error", "timeout"}:
            flags.append("hit_miss")
        calls = rec.llm_calls if rec else []
        if any(call.token_source == "estimated" for call in calls):
            flags.append("estimated_usage")
        if outcome == "timeout" and not calls:
            flags.append("timeout_usage_unknown")
        grade = grade_by.get(it.qid) if needs_grade else None
        rows.append(
            {
                "qid": it.qid,
                "category": str(it.category),
                "answerable": it.answerable,
                "status": str(rec.status) if rec else "missing",
                "outcome": outcome,
                "graded": ("yes" if grade else "no") if needs_grade else "n/a",
                "answer_score": "" if grade is None else grade.answer_score,
                "evidence_score": ""
                if grade is None or grade.evidence_score is None
                else grade.evidence_score,
                "gold_pages_found": f"{found}/{need}" if it.answerable and rec else "",
                "latency_ms": "" if rec is None else rec.latency_ms,
                "input_tokens": sum(c.input_tokens for c in calls) if rec else "",
                "output_tokens": sum(c.output_tokens for c in calls) if rec else "",
                "cost_usd": round(sum(c.cost_usd for c in calls), 6) if rec else "",
                "retries": "" if rec is None else rec.retries,
                "error_stage": "" if rec is None else rec.error_stage or "",
                "detected_models": "" if rec is None else "|".join(rec.detected_models),
                "flags": ";".join(flags),
            }
        )
    return rows


def build_report(
    items: list[EvalItem],
    records: list[RunRecord],
    grades: list[Grade] | None,
    warnings: dict[str, list[str]],
    k: int = 5,
) -> dict[str, Any]:
    def metrics(subset: list[EvalItem]) -> dict[str, Any]:
        return compute_metrics(subset, records, grades, k=k, timeout_ms=TIMEOUT_MS)

    m = metrics(items)
    rows = item_rows(items, records, grades, k)
    by_flag = {
        f: [r["qid"] for r in rows if f in r["flags"].split(";")]
        for f in ("ungraded", "false_refusal", "unsupported_answer", "error", "timeout", "missing")
    }
    return {
        "notice": NOTICE,
        "k": k,
        "integrity": {
            "status": "INCOMPLETE" if warnings["missing_records"] else "OK",
            "missing_records": warnings["missing_records"],
            "grades_unused": warnings["grades_unused"],
        },
        "metrics": m,
        "by_category": {
            c: metrics([i for i in items if str(i.category) == c])
            for c in sorted({str(i.category) for i in items})
        },
        "by_answerable": {
            "answerable": metrics([i for i in items if i.answerable]),
            "no_evidence": metrics([i for i in items if not i.answerable]),
        },
        "auxiliary": _hit_detail(items, {r.qid: r for r in records}, k),
        "lists": by_flag,
        "rows": rows,
    }


# ───────────────────────────── 렌더링 ─────────────────────────────
def _f(v: Any) -> str:
    return "–" if v is None else f"{v:.4f}" if isinstance(v, float) else str(v)


def _ans(m: dict[str, Any]) -> str:
    if m["answer_accuracy"] is None:
        return f"**미확정** (미채점 {m['n_ungraded']}개, 참고용 부분값 {_f(m['answer_accuracy_partial'])})"
    return _f(m["answer_accuracy"])


def render_markdown(rep: dict[str, Any], run_id: str, inputs: dict[str, dict[str, Any]]) -> str:
    m, k, integ = rep["metrics"], rep["k"], rep["integrity"]
    usage_note = (
        " — **추정치 포함(가짜 백엔드 등): 비용 0은 무료 호출이 아님**"
        if m["tokens"]["n_estimated_calls"] > 0
        else ""
    )
    lines = [f"# 평가 실행 리포트 — {run_id}", "", f"> {NOTICE}", "", f"> {HIT_SCOPE}", ""]
    if integ["status"] != "OK":
        lines += [
            f"> ⚠ **기록 누락 {len(integ['missing_records'])}문항** (실행이 끝나지 않았거나 일부만 기록됨): "
            f"{integ['missing_records']}. 지표 규칙상 이 문항은 0점·실패로 계산되었다.",
            "",
        ]
    if m["n_ungraded"]:
        lines += [
            f"> ⚠ **미채점 {m['n_ungraded']}문항** — Answer Accuracy 는 미확정이다: {m['ungraded_qids']}",
            "",
        ]
    if integ["grades_unused"]:
        lines += [
            f"> ℹ 점수에 쓰이지 않은 채점(정답형이 아니거나 답하지 않은 문항): {integ['grades_unused']}",
            "",
        ]
    lines += ["## 입력 파일", "| 파일 | SHA-256 | 바이트 |", "|---|---|---|"]
    lines += [f"| {n} | `{v['sha256']}` | {v['bytes']} |" for n, v in inputs.items()]
    lines += [
        "",
        f"## 1. 내부 핵심 지표 (전체 {m['n_items']}문항: 정답형 {m['n_answerable']} / 근거 없음 {m['n_no_evidence']})",
        "| 지표 | 값 | 분모·규칙 (`metrics.py`) |",
        "|---|---|---|",
        f"| Answer Accuracy | {_ans(m)} | 전체 문항. 오류·타임아웃·누락 0점, 정답형 거부 0점, 근거 없음 문항은 거부해야 1점 |",
        f"| Evidence Accuracy | {_f(m['evidence_accuracy'])} (채점 {m['n_evidence_graded']}개) | 정책 `{m['evidence_policy']}`: 채점된 ANSWERED 정답형 (정답형 전체 분모 `answerable_all` 로 보면 {_f(m['evidence_by_policy']['answerable_all'])}) |",
        f"| Hit@{k} | {_f(m[f'hit@{k}'])} | 정답형 전체, gold 중 하나라도 상위 {k} 안(OR) |",
        f"| Hit_all@{k} | {_f(m[f'hit_all@{k}'])} | 정답형 전체, gold 전부가 상위 {k} 안(AND, 다중 근거 진단) |",
        f"| 거부 정확도 | {_f(m['abstention_accuracy'])} | 전체 문항 |",
        f"| 근거 없음 문항 거부율 | {_f(m['no_evidence_refusal_rate'])} | 근거 없음 문항 |",
        f"| 정답형 부당 거부율 | {_f(m['false_refusal_rate'])} | 정답형 |",
        f"| 근거 없음 문항 답변율 | {_f(m['unsupported_answer_rate'])} | 근거 없음 문항 |",
        "",
        "## 2. 보조 지표 (진단용)",
        "| 항목 | 값 |",
        "|---|---|",
        f"| 성공률 | {_f(m['success_rate'])} |",
        f"| 오류 / 타임아웃 / 누락 | {m['n_error']} / {m['n_timeout']} / {m['n_missing']} |",
        f"| 지연 P50 / P95 / 평균 (ms, 완료 {m['latency_ms']['n_completed']}건) | {_f(m['latency_ms']['p50'])} / {_f(m['latency_ms']['p95'])} / {_f(m['latency_ms']['mean'])} |",
        f"| 토큰 합계 (문항당) | {m['tokens']['total']} ({_f(m['tokens']['avg_per_question'])}){usage_note} |",
        f"| 비용 USD 합계 (문항당) | {m['cost_usd']['total']:.6f} ({m['cost_usd']['per_question']:.6f}){usage_note} |",
        f"| 완전 Hit@{k} (gold 2쪽 이상 {rep['auxiliary']['complete_hit_n_multi_gold']}문항) | {_f(rep['auxiliary'][f'complete_hit@{k}'])} |",
        f"| gold 쪽 찾은 정도 (없음/일부/전부) | {rep['auxiliary']['gold_found_distribution']} |",
        "",
    ]
    if m["n_timeout"]:
        lines += [
            "> ⚠ 타임아웃에서는 토큰 사용량·비용을 알 수 없어 0으로 기록될 수 있다. "
            "기록된 0은 실제 사용량 0의 증거가 아니다. 이미 기록된 LLMCall은 합계에 포함된다.",
            "",
        ]
    lines += [
        "## 3. 문항 유형별",
        "| 유형 | 문항 | Answer Accuracy | Evidence Accuracy (채점 수) | "
        f"Hit@{k} | 성공률 | 오류 | 타임아웃 | 누락 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for c, g in rep["by_category"].items():
        lines.append(
            f"| {c} | {g['n_items']} | {_ans(g)} | {_f(g['evidence_accuracy'])} ({g['n_evidence_graded']}) | "
            f"{_f(g[f'hit@{k}'])} | {_f(g['success_rate'])} | {g['n_error']} | {g['n_timeout']} | {g['n_missing']} |"
        )
    a, n = rep["by_answerable"]["answerable"], rep["by_answerable"]["no_evidence"]
    lines += [
        "",
        "## 4. 정답형 / 근거 없음 문항 구분",
        "| 구분 | 문항 | Answer Accuracy | 부당 거부율 | 거부율(근거 없음) | 근거 없음 문항 답변율 |",
        "|---|---|---|---|---|---|",
        f"| 정답형 | {a['n_items']} | {_ans(a)} | {_f(a['false_refusal_rate'])} | – | – |",
        f"| 근거 없음 | {n['n_items']} | {_ans(n)} | – | {_f(n['no_evidence_refusal_rate'])} | {_f(n['unsupported_answer_rate'])} |",
        "",
        "## 5. 확인이 필요한 문항 (원인 분석은 `items.csv`)",
    ]
    names = {
        "ungraded": "미채점",
        "error": "오류",
        "timeout": "타임아웃",
        "missing": "기록 누락",
        "false_refusal": "정답형 부당 거부",
        "unsupported_answer": "근거 없음 문항에 답함",
    }
    lines += [
        f"- {names[f]}: {len(q)}개 {q if q else ''}".rstrip() for f, q in rep["lists"].items()
    ]
    lines += [
        "",
        "## 해석 주의",
        "- 위 수치는 팀 내부 지표다. 대회 점수(Composite)·순위·일별 제출 점수와 같다고 보지 않는다.",
        "- 지표 정의는 `src/brag/evaluate/metrics.py` 가 원본이며 이 리포트는 계산을 바꾸지 않았다.",
        "- Answer Accuracy 의 채점은 사람이 한 `grades.jsonl` 에 의존한다. 미채점이 있으면 확정값이 아니다.",
        "",
    ]
    return "\n".join(lines)


def render_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


# ───────────────────────────── 출력 보호·실행 ─────────────────────────────
def check_out_dir(out: Path) -> str | None:
    """--out 은 아직 없는 폴더(상위 폴더는 있어야 함) 또는 빈 폴더만 허용한다. 문제가 있으면 이유."""
    if out.is_symlink():
        return f"--out 이 심볼릭 링크입니다: {out}"
    if out.exists():
        if not out.is_dir():
            return f"--out 경로에 이미 파일이 있습니다: {out} (덮어쓰지 않습니다)"
        if any(out.iterdir()):
            return f"--out 폴더가 비어 있지 않습니다: {out} (기존 결과를 덮어쓰지 않습니다. 새 폴더를 쓰세요)"
    elif not out.parent.is_dir():
        return f"--out 의 상위 폴더가 없습니다: {out.parent} (자동으로 만들지 않습니다)"
    return None


def write_outputs(out: Path, files: dict[str, str]) -> None:
    """쓰기 직전 재검사하고 새 파일만 생성한다. 실패하면 직접 만든 파일만 정리한다."""
    if problem := check_out_dir(out):
        raise ValueError(problem)
    created = not out.exists()
    if created:
        out.mkdir()
    if problem := check_out_dir(out):
        raise ValueError(problem)
    done: list[Path] = []
    try:
        for name, text in files.items():
            target = out / name
            with target.open("x", encoding="utf-8", newline="\n") as stream:
                done.append(target)
                stream.write(text)
    except BaseException:
        for path in done:
            path.unlink(missing_ok=True)
        if created and not any(out.iterdir()):
            out.rmdir()
        raise


def _file_info(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def generate(
    eval_path: Path, records_path: Path, grades_path: Path | None, out: Path, k: int = 5
) -> int:
    """리포트를 만든다. 종료 코드: 0 성공(경고 포함), 2 입력·출력 경로 문제. 내부 쓰기 실패는 예외로 종료(1)."""
    problem = check_out_dir(out)
    if problem:
        print(f"입력 오류: {problem}")
        return 2
    errors: list[str] = []
    items = _load(eval_path, EvalItem, "평가셋", errors)
    records = _load(records_path, RunRecord, "실행 기록", errors)
    grades = _load(grades_path, Grade, "채점", errors) if grades_path else None
    warnings: dict[str, list[str]] = {}
    if not errors:
        errors, warnings = check_integrity(items, records, grades)
    if errors:
        print("입력 무결성 문제로 점수를 계산하지 않았습니다:")
        print("\n".join(f"  - {e}" for e in errors))
        return 2

    rep = build_report(items, records, grades, warnings, k)
    inputs = {eval_path.name: _file_info(eval_path), records_path.name: _file_info(records_path)}
    if grades_path:
        inputs[grades_path.name] = _file_info(grades_path)
    run_id = records[0].run_id
    summary = {key: v for key, v in rep.items() if key != "rows"} | {
        "run_id": run_id,
        "inputs": inputs,
    }
    write_outputs(
        out,
        {
            "report.md": render_markdown(rep, run_id, inputs),
            "items.csv": render_csv(rep["rows"]),
            "summary.json": json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        },
    )
    m = rep["metrics"]
    print(f"리포트 생성: {out}  ({', '.join(OUT_FILES)})")
    print(
        f"문항 {m['n_items']}개, 무결성 {rep['integrity']['status']}, 미채점 {m['n_ungraded']}개, "
        f"Answer Accuracy {'미확정' if m['answer_accuracy'] is None else m['answer_accuracy']}"
    )
    return 0
