"""Offline aggregate audit. Reads public/team development records; never calls APIs.

Question IDs are used solely to join stored records to original questions, not as
algorithm inputs. Gold fields, raw answers and evidence bodies are never printed.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from brag.schemas import RunRecord
from brag.subq.adapters import from_result
from brag.subq.completeness import diagnose, render_subq
from brag.subq.tracking import trace_evidence


def audit(records: Path, questions: Path) -> dict[str, object]:
    question_map = {}
    for line in questions.read_text(encoding="utf-8-sig").splitlines():
        row = json.loads(line)
        if row["qid"] in question_map:
            raise ValueError("duplicate question join key")
        question_map[row["qid"]] = row["question"]
    counts: Counter = Counter()
    reasons: Counter = Counter()
    statuses: Counter = Counter()
    for line in records.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        counts["records"] += 1
        result = RunRecord.model_validate_json(line)
        statuses[result.status.value] += 1
        question = question_map.get(result.qid)
        if question is None:
            counts["missing_question"] += 1
            continue
        plan = from_result(question, result)
        counts["joined_records"] += 1
        counts["serialized_rewrite_records"] += plan.source == "serialized_rewrite"
        counts["requirements"] += len(plan.requirements)
        hits = [hit for stage in result.retrieval.values() for hit in stage]
        traces = trace_evidence(plan, hits, [])
        for trace in traces:
            reasons.update(trace.unresolved)
        diagnosis = diagnose(traces, result, tuple(hit.chunk_id for hit in hits))
        counts["explicitly_linked_requirements"] += sum(bool(t.linked_ids) for t in traces)
        counts["unknown_evidence"] += sum(t.check.state == "unknown" for t in traces)
        counts["confirmed_omissions"] += sum(
            r.answer.state == "missing" for r in diagnosis.requirements
        )
        counts["confirmed_conflicts"] += sum(
            r.answer.state == "conflict" for r in diagnosis.requirements
        )
        counts["citations_outside_recorded_retrieval"] += len(diagnosis.out_of_context_citations)
        counts["added_context_chars"] += len(render_subq(plan))
    return {
        "counts": dict(counts),
        "provenance_rate": (
            counts["explicitly_linked_requirements"] / counts["requirements"]
            if counts["requirements"]
            else None
        ),
        "evidence_states": {
            "SUPPORTED": 0,
            "CONTRADICTED": 0,
            "UNKNOWN": counts["unknown_evidence"],
        },
        "untraceable_reasons": dict(reasons),
        "record_statuses": dict(statuses),
        "partial_evidence_cases": "NOT_MEASURABLE",
        "omission_diagnosability_rate": "NOT_MEASURABLE",
        "wrong_evidence_links": "NOT_MEASURABLE",
        "api_calls": 0,
        "semantic_accuracy": "UNMEASURED",
        "false_positive_rate": "UNMEASURED (no semantic adjudication)",
        "note": "Serialized fragments are not verified requirements; no query-source links inferred. "
        "Citation mismatch is relative to recorded retrieval, not a false-answer judgment.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--questions", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.records, args.questions), ensure_ascii=False))


if __name__ == "__main__":
    main()
