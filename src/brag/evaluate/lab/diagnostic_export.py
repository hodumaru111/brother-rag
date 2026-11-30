"""Opt-in bridge for verified synthetic exports; writes a separate versioned sidecar."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from .contracts import LAB_VERSION, ErrorType, Grade, Outcome
from .diagnostic_contracts import (
    DIAGNOSTIC_POLICY_VERSION,
    DiagnosticInput,
    EvidencePointer,
    Execution,
    FactRequirement,
    Stage,
)
from .diagnostics import diagnose, summarize_diagnostics
from .export import VerifiedExport
from .paths import _no_links
from .storage import write_atomic


def _flag(value):
    if value is None or type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)  # Existing SQLite export contract uses integer Boolean fields.
    raise ValueError("invalid_export_boolean")


def _index(rows):
    result = {}
    for row in rows:
        key = (row["round"], row["qid"])
        if type(key[0]) is not int or key[0] < 0 or not isinstance(key[1], str):
            raise ValueError("invalid_export_item_key")
        if key in result:
            raise ValueError("duplicate_export_item")
        result[key] = row
    return result


def inputs_from_mock_export(snapshot: VerifiedExport):
    if not isinstance(snapshot, VerifiedExport):
        raise ValueError("verified_export_required")
    if snapshot.manifest.get("state") != "complete" or snapshot.freshness != "current":
        raise ValueError("incomplete_or_stale_export")
    man = json.loads(snapshot.files["run_manifest.json"])
    if (
        man.get("mock") is not True
        or man.get("adapter") != "mock"
        or man.get("lab_version") != LAB_VERSION
        or man.get("real_usage", {}).get("api_calls") != 0
    ):
        raise ValueError("synthetic_only_bridge_not_real_trace_adapter")
    run_id = man["run_id"]
    if run_id != snapshot.manifest["run_id"]:
        raise ValueError("run_id_mismatch")
    exams = _index(snapshot.jsonl("exam.jsonl"))
    golds = _index(snapshot.jsonl("gold.jsonl"))
    grades = _index(snapshot.jsonl("grades.jsonl"))
    responses = _index(snapshot.jsonl("responses.jsonl"))
    if set(exams) != set(golds) or set(grades) - set(exams) or set(responses) - set(grades):
        raise ValueError("export_item_binding")
    result = []
    for (round_index, qid), _exam in exams.items():
        gold, raw = golds[round_index, qid], grades.get((round_index, qid))
        response = responses.get((round_index, qid))
        grade = None
        execution, refused = Execution.NOT_RUN, None
        pointers = [
            EvidencePointer(
                "gold", Stage.GOLD, "export:gold.jsonl", "synthetic_generator_contract"
            ),
            EvidencePointer(
                "exec", Stage.EXECUTION, "export:grades.jsonl", "exported_final_status"
            ),
        ]
        response_ids, grade_ids = (), ()
        if raw is not None:
            grade = Grade(
                qid,
                round_index,
                Outcome(raw["outcome"]),
                ErrorType(raw["error_type"]) if raw["error_type"] else None,
                raw["behavior"],
                _flag(raw["value_match"]),
                raw["facts_covered"],
                raw["facts_total"],
                _flag(raw["evidence_ok"]),
                raw["note"] or "",
            )
            pointers.append(
                EvidencePointer(
                    "grade", Stage.GENERATION, "export:grades.jsonl", "existing_synthetic_grader"
                )
            )
            grade_ids = ("grade",)
            if grade.outcome == Outcome.TIMEOUT:
                execution = Execution.TIMEOUT
            elif grade.outcome == Outcome.ERROR:
                execution = (
                    Execution.MISSING
                    if grade.error_type == ErrorType.MISSING_RESPONSE
                    else Execution.UNKNOWN
                )
            elif response is None or not isinstance(response.get("answer"), str):
                raise ValueError("graded_response_missing")
            else:
                execution, refused = Execution.SUCCESS, response["refused"]
                pointers.append(
                    EvidencePointer(
                        "response",
                        Stage.GENERATION,
                        "export:responses.jsonl",
                        "observed_mock_response",
                    )
                )
                response_ids = ("response",)
        requirements = tuple(
            FactRequirement("fact-" + str(i + 1), ()) for i in range(len(gold["key_facts"]))
        )
        # Legacy Gold has a flat citation set, not verified per-fact AND/OR bindings.
        # Do not synthesize retrieval/context/citation traces from a public question.
        result.append(
            DiagnosticInput(
                run_id,
                qid,
                round_index,
                "synthetic_fixture",
                True,
                _flag(gold["answerable"]),
                requirements,
                execution,
                refused=refused,
                grade=grade,
                evidence=tuple(pointers),
                grade_evidence_ids=grade_ids,
                response_evidence_ids=response_ids,
                gold_evidence_ids=("gold",),
                execution_evidence_ids=("exec",),
            )
        )
    return tuple(result)


def diagnose_mock_export(snapshot):
    return tuple(diagnose(item) for item in inputs_from_mock_export(snapshot))


def write_diagnostic_sidecar(snapshot, diagnoses, output_dir: Path, *, source_dir: Path):
    """New directory only. The existing run and its export files are never written."""
    if not isinstance(snapshot, VerifiedExport):
        raise ValueError("verified_export_required")
    _no_links(source_dir)
    _no_links(output_dir)
    src, dest = source_dir.resolve(strict=True), output_dir.resolve()
    if dest == src or dest.is_relative_to(src) or src.is_relative_to(dest):
        raise ValueError("sidecar_must_be_outside_source_run")
    source_manifest_bytes = (src / "export_manifest.json").read_bytes()
    if json.loads(source_manifest_bytes) != snapshot.manifest:
        raise ValueError("source_export_binding")
    rows = tuple(diagnoses)
    # Binding to this immutable snapshot also prevents combining unrelated or partial reports.
    expected = diagnose_mock_export(snapshot)
    if rows != expected:
        raise ValueError("diagnoses_not_bound_to_snapshot")
    summary = summarize_diagnostics(rows)
    dest.mkdir(parents=True, exist_ok=False)
    _no_links(dest)
    metadata = {
        "state": "in_progress",
        "diagnostic_policy_version": DIAGNOSTIC_POLICY_VERSION,
        "source_generation": snapshot.manifest["generation"],
        "source_manifest_sha256": hashlib.sha256(source_manifest_bytes).hexdigest(),
        "run_id": snapshot.manifest["run_id"],
    }
    write_atomic(dest / "diagnostic_manifest.json", json.dumps(metadata, ensure_ascii=False))
    raw = "".join(json.dumps(asdict(row), ensure_ascii=False) + "\n" for row in rows)
    write_atomic(dest / "diagnostics.jsonl", raw)
    legacy = json.loads(snapshot.files["error_analysis.json"])
    summary["legacy_error_analysis"] = {
        "observed": legacy.get("observed", {}),
        "inferred_causes": legacy.get("inferred_causes"),
        "contract": "unchanged_error_analysis_json",
    }
    summary_raw = json.dumps(summary, ensure_ascii=False, indent=2)
    write_atomic(dest / "diagnostic_summary.json", summary_raw)
    metadata.update(
        state="complete",
        files={
            "diagnostics.jsonl": hashlib.sha256(raw.encode()).hexdigest(),
            "diagnostic_summary.json": hashlib.sha256(summary_raw.encode()).hexdigest(),
        },
    )
    write_atomic(
        dest / "diagnostic_manifest.json", json.dumps(metadata, ensure_ascii=False, indent=2)
    )
    return metadata
