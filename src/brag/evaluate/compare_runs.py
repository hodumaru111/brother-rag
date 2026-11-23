"""Offline before/after comparison; internal metrics only, never causal attribution."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from brag.evaluate.metrics import compute_metrics, final_hits, is_hit
from brag.io import read_jsonl
from brag.schemas import COMPLETED, EvalItem, Grade, RunRecord, Status


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _track(path, inputs):
    path = Path(path).resolve(strict=True)
    digest = _sha(path)
    if path in inputs and inputs[path] != digest:
        raise ValueError("input changed during comparison")
    inputs[path] = digest
    return path


def _load(path, model, inputs):
    path = _track(path, inputs)
    try:
        rows = [model.model_validate(row) for row in read_jsonl(path)]
        for row in rows:
            json.dumps(row.model_dump(mode="json"), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{path.name}: invalid JSONL/schema or non-finite value") from exc
    ids = [row.qid for row in rows]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: duplicate qid")
    return rows


def _hash_value(value):
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
    ):
        raise ValueError("invalid SHA-256 metadata")
    return value


def _run(folder, items, snapshot, expected, inputs):
    folder = Path(folder).resolve(strict=True)
    records = _load(folder / "records.jsonl", RunRecord, inputs)
    grade_path = folder / "grades.jsonl"
    grades = _load(grade_path, Grade, inputs) if grade_path.exists() else []
    # 단일 실행 리포트(run_report)와 같은 규칙: 빈 records 는 중단된 실행이다. 전 문항을 '기록 누락=악화'로
    # 분류하지 않고 거부한다. (빈 grades 는 미채점 → 비교 불가로 남기는 것이 안전해 허용한다)
    if not records:
        raise ValueError("records.jsonl: empty file")
    meta_path = folder / "meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(_track(meta_path, inputs).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError("invalid meta.json") from exc
        if not isinstance(meta, dict):
            raise ValueError("meta.json must be an object")
    qids = {it.qid for it in items}
    if any(row.qid not in qids for row in records + grades):
        raise ValueError("record/grade qid outside supplied evaluation set")
    run_ids = {row.run_id for row in records + grades}
    if meta.get("run_id") is not None:
        run_ids.add(meta["run_id"])
    if len(run_ids) > 1:
        raise ValueError("mixed or mismatched run_id")
    if any(g.qid not in {r.qid for r in records} for g in grades):
        raise ValueError("grade without a run record")
    versions = {}
    for key in ("git_sha", "config_name"):
        values = {getattr(row, key) for row in records}
        if meta.get(key) is not None:
            values.add(meta[key])
        if len(values) > 1:
            raise ValueError(f"mixed or mismatched {key}")
        versions[key] = next(iter(values), None)
    meta_fields = (
        "run_id",
        "git_sha",
        "config_name",
        "eval_sha256",
        "chunks_sha256",
        "prompt_sha256",
    )
    meta_missing = [key for key in meta_fields if meta.get(key) is None]
    hashes = []
    if meta.get("eval_sha256") is not None:
        hashes.append(_hash_value(meta["eval_sha256"]))
    if snapshot:
        if not _load(snapshot, EvalItem, inputs):
            raise ValueError("empty evaluation snapshot")
        hashes.append(inputs[Path(snapshot).resolve()])
    dataset = "MISMATCH" if any(h != expected for h in hashes) else "MATCH" if hashes else "UNKNOWN"
    config = folder / "config.yaml"
    conditions = {
        "git_sha": versions["git_sha"],
        "config_sha256": inputs[_track(config, inputs)] if config.exists() else None,
        "chunks_sha256": _hash_value(meta.get("chunks_sha256")),
        "prompt_sha256": _hash_value(meta.get("prompt_sha256")),
        "models": sorted({c.model for r in records for c in r.llm_calls}) or None,
    }
    return {
        "records": records,
        "grades": grades,
        "run_id": next(iter(run_ids), None),
        "dataset": dataset,
        "eval_sha256": hashes,
        "eval_identity_source": (["meta.eval_sha256"] if meta.get("eval_sha256") else [])
        + (["caller_snapshot"] if snapshot else []),
        "records_sha256": inputs[(folder / "records.jsonl").resolve()],
        "grades_sha256": inputs[grade_path.resolve()] if grade_path.exists() else None,
        "conditions": conditions,
        "meta_present": meta_path.exists(),
        "meta_missing_fields": meta_missing if meta_path.exists() else list(meta_fields),
    }


def _side(item, record, grade, allowed):
    status = str(record.status) if record else "missing"
    metric = compute_metrics([item], [record] if record else [], [grade] if grade else [])
    if not record or record.status not in COMPLETED:
        outcome = status
    elif record.status == Status.INSUFFICIENT_EVIDENCE:
        outcome = "false_refusal" if item.answerable else "normal_refusal"
    elif not item.answerable:
        outcome = "unsupported_answer"
    else:
        outcome = "answered_graded" if grade else "answered_ungraded"
    evidence = metric["evidence_accuracy"]
    if grade is None or grade.evidence_score is None:
        evidence = (
            None  # Preserve raw compute_metrics result separately; never call None a manual zero.
        )
    calls = record.llm_calls if record else []
    usage = allowed and record is not None
    return {
        "status": status,
        "outcome": outcome,
        "latency_ms": round(record.latency_ms, 1) if usage else None,
        "tokens": sum(c.input_tokens + c.output_tokens for c in calls) if usage else None,
        "cost_usd": round(sum(c.cost_usd for c in calls), 6) if usage else None,
        "usage_estimated": any(c.token_source == "estimated" for c in calls) if usage else None,
        "usage_unknown": bool(record and record.status == Status.TIMEOUT and not calls)
        if usage
        else None,
        "over_deadline": bool(metric["n_timeout"]),
        "hit5": bool(record and is_hit(final_hits(record), item, 5))
        if item.answerable and allowed
        else None,
        "answer_score": metric["answer_accuracy"] if allowed else None,
        "evidence_score": evidence if allowed else None,
    }


def _classify(before, after, allowed):
    if not allowed:
        return "INCOMPARABLE", "evaluation identity unverified or mismatched"

    def bad(side):
        return side["status"] not in {str(st) for st in COMPLETED} or side["over_deadline"]

    if bad(after):
        return (
            ("WORSENED", "execution failure or deadline")
            if not bad(before)
            else ("INCOMPARABLE", "failed/missing/late records; no quality improvement claim")
        )
    if bad(before):
        return "INCOMPARABLE", "execution recovered; baseline quality unavailable"
    if any(
        side["outcome"].startswith("answered_")
        and (side["answer_score"] is None or side["evidence_score"] is None)
        for side in (before, after)
    ):
        return "INCOMPARABLE", "manual grading incomplete; retrieval delta remains diagnostic"
    changes = [
        after[key] - before[key]
        for key in ("hit5", "answer_score", "evidence_score")
        if before[key] is not None and after[key] is not None
    ]
    if any(v > 0 for v in changes) and any(v < 0 for v in changes):
        return "INCOMPARABLE", "metric directions conflict"
    if any(v > 0 for v in changes):
        return "IMPROVED", "observed comparable metric increase"
    if any(v < 0 for v in changes):
        return "WORSENED", "observed comparable metric decrease"
    return "UNCHANGED", "comparable metric values unchanged; inspect status transition"


def _flat(value, prefix=""):
    out = {}
    for key, child in value.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(child, dict):
            out.update(_flat(child, name))
        elif child is None or isinstance(child, (int, float)):
            out[name] = child
    return out


def compare(eval_path, before, after, *, before_eval=None, after_eval=None):
    """Return analysis plus input fingerprints; no network or file writes."""
    inputs = {}
    items = _load(eval_path, EvalItem, inputs)
    if not items:
        raise ValueError("empty evaluation set")
    expected = inputs[Path(eval_path).resolve()]
    runs = [
        _run(path, items, snap, expected, inputs)
        for path, snap in ((before, before_eval), (after, after_eval))
    ]
    allowed = all(run["dataset"] == "MATCH" for run in runs)
    conditions = {}
    for key in runs[0]["conditions"]:
        left, right = (run["conditions"][key] for run in runs)
        conditions[key] = (
            "UNKNOWN" if left is None or right is None else "SAME" if left == right else "DIFFERENT"
        )
    rows, summaries = [], []
    for run in runs:
        records = {r.qid: r for r in run["records"]}
        grades = {g.qid: g for g in run["grades"]}
        run["sides"] = {
            it.qid: _side(it, records.get(it.qid), grades.get(it.qid), allowed) for it in items
        }
        complete = all(
            it.qid in grades and grades[it.qid].evidence_score is not None
            for it in items
            if it.answerable and it.qid in records and records[it.qid].status == Status.ANSWERED
        )
        summaries.append(
            {
                "run_id": run["run_id"],
                "dataset": run["dataset"],
                "eval_sha256": run["eval_sha256"],
                "eval_identity_source": run["eval_identity_source"],
                "records_sha256": run["records_sha256"],
                "grades_sha256": run["grades_sha256"],
                "conditions": run["conditions"],
                "n_records": len(records),
                "missing_qids": sorted({it.qid for it in items} - records.keys()),
                "evidence_grading_complete": complete,
                "metrics": compute_metrics(items, run["records"], run["grades"])
                if allowed
                else None,
            }
        )
    for item in items:
        left, right = (run["sides"][item.qid] for run in runs)
        label, reason = _classify(left, right, allowed)
        row = {
            "qid": item.qid,
            "category": str(item.category),
            "answerable": item.answerable,
            "classification": label,
            "reason": reason,
        }
        for key in left:
            row[f"before_{key}"], row[f"after_{key}"] = left[key], right[key]
        for key in ("hit5", "answer_score", "evidence_score"):
            delta = (
                round(right[key] - left[key], 6)
                if left[key] is not None and right[key] is not None
                else None
            )
            row[f"delta_{key}"] = delta
            row[f"{key}_direction"] = (
                "n/a" if delta is None else "up" if delta > 0 else "down" if delta < 0 else "same"
            )
        # 자원 지표는 낮을수록 좋아 정확도와 방향이 반대다. 분류에는 쓰지 않고 관측값만 기록한다.
        for key in ("latency_ms", "tokens", "cost_usd"):
            row[f"delta_{key}"] = (
                round(right[key] - left[key], 6)
                if left[key] is not None and right[key] is not None
                else None
            )
        row["usage_caveat"] = ";".join(
            name
            for name, flag in (
                ("estimated_usage", left["usage_estimated"] or right["usage_estimated"]),
                ("timeout_usage_unknown", left["usage_unknown"] or right["usage_unknown"]),
            )
            if flag
        )
        rows.append(row)
    deltas = {}
    if allowed:
        a, b = (_flat(run["metrics"]) for run in summaries)
        for key in sorted(a.keys() | b.keys()):
            x, y = a.get(key), b.get(key)
            deltas[key] = round(y - x, 6) if x is not None and y is not None else None
        if not all(run["evidence_grading_complete"] for run in summaries):
            deltas["evidence_accuracy"] = None
    result = {
        "notice": "Team internal metrics, not official competition scores. Observed differences are not causal evidence.",
        "dataset_comparable": allowed,
        "eval_sha256": expected,
        "condition_checks": conditions,
        "same_conditions_verified": False,  # Stored metadata cannot prove all runtime conditions.
        "warnings": [
            "Missing metadata means UNKNOWN, never identical conditions.",
            "Missing records/errors/timeouts remain in compute_metrics denominators.",
            "Ungraded scores are unfinalized; raw evidence metric may treat a missing Grade.evidence_score as zero.",
            "P95 uses completed records only; inspect completion/missing/error counts before interpreting speed or cost.",
        ],
        "before": summaries[0],
        "after": summaries[1],
        "metric_deltas": deltas,
        "classification_counts": dict(Counter(row["classification"] for row in rows)),
        "n_items": len(rows),
        "n_comparable": sum(row["classification"] != "INCOMPARABLE" for row in rows),
        "incomparable_reasons": dict(
            Counter(row["reason"] for row in rows if row["classification"] == "INCOMPARABLE")
        ),
        "status_transitions": dict(
            Counter(f"{row['before_status']} -> {row['after_status']}" for row in rows)
        ),
        "worsened_qids": [row["qid"] for row in rows if row["classification"] == "WORSENED"],
        "metadata": [
            {
                "run_id": run["run_id"],
                "meta_present": run["meta_present"],
                "meta_missing_fields": run["meta_missing_fields"],
            }
            for run in runs
        ],
        "items": rows,
        "inputs": [{"name": path.name, "sha256": sha} for path, sha in inputs.items()],
    }
    return result, inputs


def _qids(rows, label):
    return [row["qid"] for row in rows if row["classification"] == label]


def _markdown(result):
    before, after = result["before"], result["after"]
    rows = result["items"]
    counts = result["classification_counts"]
    lines = [
        "# 평가 실행 전후 비교 (Before / After)",
        "",
        "> 팀 내부 지표이며 대회 공식 점수·순위가 아니다. 관찰된 차이는 원인(인과)의 증거가 아니다.",
        "",
        "## 1. 비교 대상 실행",
        "",
        "| | Before | After |",
        "|---|---|---|",
        f"| run_id | {before['run_id']} | {after['run_id']} |",
        f"| 기록 수 | {before['n_records']} | {after['n_records']} |",
        f"| records SHA-256 | {before['records_sha256'][:16]}… | {after['records_sha256'][:16]}… |",
        f"| 평가셋 동일성 | {before['dataset']} | {after['dataset']} |",
        f"| 동일성 근거 | {', '.join(before['eval_identity_source']) or '없음'} "
        f"| {', '.join(after['eval_identity_source']) or '없음'} |",
        "",
        f"기준 평가셋 SHA-256: `{result['eval_sha256']}`",
        "",
    ]
    if not result["dataset_comparable"]:
        lines += [
            "**평가셋 동일성을 확인하지 못해(불일치 또는 확인 불가) 점수 변화 비교를 차단했다.**",
            "모든 문항이 비교 불가이며 집계 지표·증감은 계산하지 않는다.",
            "",
        ]
    lines += [
        "## 2. 문항 분류",
        "",
        f"- 전체 {result['n_items']}문항, 비교 가능 {result['n_comparable']}문항",
        f"- 개선 {counts.get('IMPROVED', 0)} / 악화 {counts.get('WORSENED', 0)} / "
        f"변화 없음 {counts.get('UNCHANGED', 0)} / 비교 불가 {counts.get('INCOMPARABLE', 0)}",
        "- 분류는 새 종합 점수가 아니라 Hit@5·Answer·Evidence 점수의 방향 정리다. "
        "지연·토큰·비용은 방향이 반대라 분류에 쓰지 않는다.",
        "",
    ]
    for title, label in (("악화", "WORSENED"), ("개선", "IMPROVED")):
        ids = _qids(rows, label)
        lines.append(f"- {title} 문항: {', '.join(ids) if ids else '없음'}")
    completed = {str(st) for st in COMPLETED}
    if result["dataset_comparable"]:
        # 진단용: 미채점 문항의 Hit@5 변화도 보이지만 위 분류(품질 판정)에는 쓰지 않는다.
        for title, direction in (("개선", "up"), ("악화", "down")):
            # 기록 누락·실행 실패·기한 초과 문항은 Hit@5 가 미확정이므로 제외한다.
            # 기한 초과(over_deadline)는 _classify() 의 실행 실패 판정(bad)과 같은 조건이다.
            ids = [
                r["qid"]
                for r in rows
                if r["hit5_direction"] == direction
                and r["before_status"] in completed
                and r["after_status"] in completed
                and not r["before_over_deadline"]
                and not r["after_over_deadline"]
            ]
            lines.append(f"- 진단용 Hit@5 {title} 문항: {', '.join(ids) if ids else '없음'}")
        lines.append(
            "  (Hit@5 변화만 본 진단 목록이며 품질 개선·악화 판정이 아니다. "
            "Hit@5 값이 미확정인 문항은 제외했다.)"
        )
    if result["incomparable_reasons"]:
        lines += ["", "비교 불가 사유:"]
        lines += [f"- {reason}: {n}문항" for reason, n in result["incomparable_reasons"].items()]
    lines += ["", "상태 전이(Before -> After):"]
    lines += [f"- {key}: {n}문항" for key, n in sorted(result["status_transitions"].items())]
    changed = [r for r in rows if r["classification"] in ("IMPROVED", "WORSENED")]
    if changed:
        lines += [
            "",
            "| qid | 분류 | Hit@5 | Answer | Evidence | 상태 변화 |",
            "|---|---|---|---|---|---|",
        ]
        for r in changed:
            lines.append(
                f"| {r['qid']} | {r['classification']} | {r['hit5_direction']} | "
                f"{r['answer_score_direction']} | {r['evidence_score_direction']} | "
                f"{r['before_status']} -> {r['after_status']} |"
            )
    mixed = [
        r["qid"]
        for r in rows
        if "up" in (r["hit5_direction"], r["answer_score_direction"])
        and "down" in (r["hit5_direction"], r["answer_score_direction"])
    ]
    if mixed:
        lines += ["", f"검색(Hit@5)과 답변 점수의 방향이 엇갈린 문항: {', '.join(mixed)}"]
    lines += [
        "",
        "## 3. 내부 지표 (증감 = after − before)",
        "",
        "| 지표 | Before | After | 증감 |",
        "|---|---:|---:|---:|",
    ]
    left, right = before["metrics"], after["metrics"]
    if left is None or right is None:
        lines.append("| 차단됨: 평가셋 동일성 미확인 | — | — | — |")
    else:
        a, b = _flat(left), _flat(right)
        for key in sorted(a.keys() | b.keys()):
            lines.append(
                f"| {key} | {a.get(key)} | {b.get(key)} | {result['metric_deltas'].get(key)} |"
            )
        lines += [
            "",
            "None = 미확정·해당 없음. Answer Accuracy 는 미채점이 있으면 None 이다(`answer_accuracy_partial` 은 참고값).",
            "전체 수치가 좋아져도 개별 문항의 악화는 위 목록에 남는다.",
        ]
    lines += [
        "",
        "## 4. 오류·누락·미채점 현황",
        "",
        f"- Before 기록 누락 qid: {before['missing_qids'] or '없음'}",
        f"- After 기록 누락 qid: {after['missing_qids'] or '없음'}",
        f"- 근거 채점 완료: before={before['evidence_grading_complete']}, "
        f"after={after['evidence_grading_complete']} (미완료면 근거 점수 증감을 숨긴다)",
    ]
    for name, run in (("Before", before), ("After", after)):
        if run["metrics"]:
            m = run["metrics"]
            lines.append(
                f"- {name}: 오류 {m['n_error']}, 타임아웃 {m['n_timeout']}, "
                f"누락 {m['n_missing']}, 미채점 {m['n_ungraded']}"
            )
    lines += ["", "## 5. 메타데이터와 실험 조건", ""]
    for name, meta in zip(("Before", "After"), result["metadata"], strict=True):
        shown = ", ".join(meta["meta_missing_fields"]) or "없음"
        lines.append(
            f"- {name} meta.json {'있음' if meta['meta_present'] else '없음'}; 없는 항목: {shown}"
        )
    lines += ["", "| 조건 | 판정 |", "|---|---|"]
    lines += [f"| {key} | {value} |" for key, value in result["condition_checks"].items()]
    lines += [
        "",
        "SAME/DIFFERENT/UNKNOWN 이며, UNKNOWN 은 동일하다는 뜻이 아니다. "
        "기록된 필드가 같아도 모든 실행 조건이 같다고 증명하지 못한다.",
        "",
        "## 6. 해석의 한계와 추가 검토",
        "",
        *[f"- {warning}" for warning in result["warnings"]],
        "- 조건이 다르면 같은 평가셋의 관찰된 변화로만 읽고 특정 변경의 효과로 단정하지 않는다.",
        "- 빠른 오류·누락으로 지연·비용이 줄어든 것을 개선으로 읽지 않는다. "
        "토큰·비용이 추정치이거나 타임아웃으로 알 수 없는 문항은 item_deltas.csv 의 `usage_caveat` 에 표시한다.",
        "- 문항별 상세(지연·토큰·비용 증감 포함)는 item_deltas.csv, 입력 해시는 comparison.json 에 있다.",
        "",
    ]
    return "\n".join(lines)


def _csv_value(value):
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def write_reports(result, inputs, out, protected):
    """Only a new directory outside input directories; no overwrites."""
    out = Path(out)
    if out.is_symlink() or out.exists():
        raise ValueError(f"output must be a new directory: {out}")
    out = out.resolve()
    protected = [*protected, *[path.parent for path in inputs]]
    if not out.parent.is_dir():
        raise ValueError(f"output parent directory does not exist: {out.parent}")
    for guarded in protected:
        if out.is_relative_to(Path(guarded).resolve()):
            raise ValueError(
                f"output overlaps protected input path: {Path(guarded).resolve()} "
                f"(requested output: {out})"
            )
    if any(_sha(path) != sha for path, sha in inputs.items()):
        raise ValueError("input changed during comparison")
    # Serialize before creating output, then remove only files this call created on write failure.
    text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    markdown = _markdown(result)
    out.mkdir()
    created = []
    try:
        for name, content in (("comparison.json", text), ("comparison.md", markdown)):
            with (out / name).open("x", encoding="utf-8", newline="") as handle:
                created.append(out / name)
                handle.write(content)
        with (out / "item_deltas.csv").open("x", encoding="utf-8-sig", newline="") as handle:
            created.append(out / "item_deltas.csv")
            writer = csv.DictWriter(handle, fieldnames=list(result["items"][0]))
            writer.writeheader()
            writer.writerows(
                {key: _csv_value(value) for key, value in row.items()} for row in result["items"]
            )
    except (OSError, UnicodeError):
        for path in reversed(created):
            path.unlink()
        out.rmdir()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("eval", "before", "after", "out"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--before-eval", help="Caller-attested historical evaluation snapshot")
    parser.add_argument("--after-eval", help="Caller-attested historical evaluation snapshot")
    args = parser.parse_args(argv)
    try:
        result, inputs = compare(
            args.eval,
            args.before,
            args.after,
            before_eval=args.before_eval,
            after_eval=args.after_eval,
        )
        protected = [args.before, args.after, *[path.parent for path in inputs]]
        write_reports(result, inputs, args.out, protected)
    except (ValueError, OSError, TypeError) as exc:
        parser.exit(2, f"Comparison failed: {exc}\n")
    print(f"Dataset comparable={result['dataset_comparable']}; {result['classification_counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
