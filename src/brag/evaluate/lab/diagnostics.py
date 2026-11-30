"""Conservative evidence-based rules. No pipeline calls, Gold edits or automatic fixes."""

from __future__ import annotations

from collections import Counter

from .contracts import Outcome
from .diagnostic_contracts import (
    GOLD_ERRORS,
    POLICIES,
    Cause,
    Diagnosis,
    DiagnosticInput,
    Execution,
    Finding,
    Stage,
)
from .diagnostic_contracts import (
    DiagnosticStatus as Status,
)


def _support(trace, fact_id, *, selected=False):
    if trace is None:
        return None
    row = next((f for f in trace.facts if f.fact_id == fact_id), None)
    if row is None or row.supported is None:
        return None
    if row.supported is False:
        return False if trace.complete else None
    refs = trace.selected_references if selected else trace.references
    if refs is None:
        return None
    if any(set(option) <= set(refs) for option in row.supporting_options):
        return True
    return False if trace.complete else None


def diagnose(item: DiagnosticInput) -> Diagnosis:
    if not isinstance(item, DiagnosticInput):
        raise ValueError("diagnostic_input_type")
    try:
        item.validate()
    except (TypeError, AttributeError, KeyError) as exc:
        raise ValueError("invalid_diagnostic_input") from exc
    findings, missing = {}, set()
    checks = {c.cause: c for c in item.checks}
    gold_disputed = any(c.cause in GOLD_ERRORS and c.verdict == "FAIL" for c in item.checks)
    usable_gold = item.gold_verified and not gold_disputed

    def add(code, status, evidence=(), absent=(), basis="", affected_stage=None):
        if code in findings:
            return
        policy = POLICIES[code]
        confidence = {Status.CONFIRMED: "HIGH", Status.SUSPECTED: "LOW"}.get(status, "UNDETERMINED")
        findings[code] = Finding(
            code,
            status,
            confidence,
            tuple(sorted(set(evidence))),
            tuple(sorted(set(absent))),
            affected_stage or policy.stage,
            policy.action,
            policy.owner,
            policy.is_error,
            basis,
        )
        missing.update(absent)

    traces = {t.stage: t for t in item.traces}
    facts = tuple(f.fact_id for f in item.requirements)
    # Human/source checks are observations with their own provenance, not raw grader labels.
    for check in item.checks:
        if check.verdict == "PASS":
            continue
        status = check.status if check.verdict == "FAIL" else Status.REVIEW_REQUIRED
        absent = []
        if POLICIES[check.cause].stage in {
            Stage.RETRIEVAL,
            Stage.CONTEXT,
            Stage.GENERATION,
            Stage.CITATION,
        }:
            if not usable_gold:
                status = Status.REVIEW_REQUIRED
                absent.append("verified_gold")
            if item.execution != Execution.SUCCESS and POLICIES[check.cause].stage in {
                Stage.GENERATION,
                Stage.CITATION,
            }:
                status = Status.REVIEW_REQUIRED
                absent.append("successful_response")
        if POLICIES[check.cause].stage == Stage.RETRIEVAL and Stage.RETRIEVAL not in traces:
            status = Status.REVIEW_REQUIRED
            absent.append("retrieval_trace")
        if POLICIES[check.cause].stage == Stage.GENERATION:
            delivered = traces.get(Stage.CONTEXT)
            if not facts or not all(_support(delivered, f) is True for f in facts):
                absent.append("delivered_context_fact_support")
                if status == Status.CONFIRMED:
                    status = Status.SUSPECTED
        if check.cause == Cause.CITATION_MISMATCH and item.citations is None:
            status = Status.REVIEW_REQUIRED
            absent.append("actual_citations")
        add(check.cause, status, check.evidence_ids, absent, "PROVENANCED_REVIEW_CHECK")

    failure = {
        Execution.TIMEOUT: Cause.TIMEOUT,
        Execution.API_ERROR: Cause.API_ERROR,
        Execution.MISSING: Cause.MISSING_RESPONSE,
        Execution.PARSE_ERROR: Cause.RESPONSE_PARSE_ERROR,
        Execution.INTERRUPTED: Cause.INTERRUPTED,
    }.get(item.execution)
    if (
        item.grade is not None
        and item.grade.outcome == Outcome.ERROR
        and item.execution == Execution.UNKNOWN
    ):
        add(
            Cause.EXECUTION_ERROR,
            Status.CONFIRMED,
            item.grade_evidence_ids,
            ("failure_kind_and_attempt_trace",),
            "FINAL_ERROR_NOT_ASSUMED_TO_BE_PROVIDER_API_ERROR",
        )
    if failure:
        add(failure, Status.CONFIRMED, item.execution_evidence_ids, basis="FINAL_EXECUTION_STATUS")
    if item.execution == Execution.NOT_RUN:
        add(
            Cause.NOT_RUN,
            Status.NOT_APPLICABLE,
            item.execution_evidence_ids,
            basis="PLANNED_NOT_EXECUTED",
        )
    if item.usage_complete is False:
        add(
            Cause.USAGE_MISSING,
            Status.CONFIRMED,
            item.usage_evidence_ids,
            basis="EXPLICIT_INCOMPLETE_USAGE_NOT_ZERO",
        )
    if not usable_gold:
        add(
            Cause.GOLD_PENDING,
            Status.REVIEW_REQUIRED,
            item.gold_evidence_ids,
            ("verified_gold",),
            "GOLD_UNVERIFIED_OR_DISPUTED",
        )

    for stage in (Stage.SOURCE, Stage.CHUNK, Stage.RETRIEVAL, Stage.CONTEXT):
        trace = traces.get(stage)
        if trace is None:
            missing.add(stage.value + "_trace")
        elif not trace.complete:
            missing.add(stage.value + "_complete_snapshot")
        if trace is not None and any(_support(trace, fact) is None for fact in facts):
            missing.add(stage.value + "_fact_support_review")
    retrieval, context = traces.get(Stage.RETRIEVAL), traces.get(Stage.CONTEXT)
    if retrieval and retrieval.selected_references is None:
        missing.add("actual_selected_references")
    if usable_gold and item.answerable is True and facts:
        if retrieval:
            coverage = [_support(retrieval, f) for f in facts]
            if all(v is False for v in coverage):
                add(
                    Cause.RETRIEVAL_MISS,
                    Status.CONFIRMED,
                    retrieval.evidence_ids,
                    basis="COMPLETE_RETRIEVAL_REVIEW_NO_SUPPORTING_FACTS",
                )
            elif any(v is False for v in coverage) and any(v is True for v in coverage):
                add(
                    Cause.MULTI_EVIDENCE_MISSING,
                    Status.CONFIRMED,
                    retrieval.evidence_ids,
                    basis="SOME_REQUIRED_FACTS_NOT_RETRIEVED",
                )
            if retrieval.cutoff is not None and retrieval.selected_references is not None:
                for f in facts:
                    if (
                        _support(retrieval, f) is True
                        and _support(retrieval, f, selected=True) is False
                    ):
                        row = next(s for s in retrieval.facts if s.fact_id == f)
                        top = set(retrieval.references[: retrieval.cutoff])
                        if not any(set(op) <= top for op in row.supporting_options):
                            add(
                                Cause.RANKING_LOSS,
                                Status.CONFIRMED,
                                retrieval.evidence_ids,
                                basis="SUPPORTING_FACT_BELOW_APPLIED_CUTOFF_AND_NOT_SELECTED",
                            )
            if (
                Stage.RERANK not in traces
                and context
                and any(
                    _support(retrieval, f, selected=True) is True and _support(context, f) is False
                    for f in facts
                )
            ):
                add(
                    Cause.CONTEXT_LOSS,
                    Status.CONFIRMED,
                    retrieval.evidence_ids + context.evidence_ids,
                    basis="ACTUAL_SELECTED_SUPPORT_MISSING_FROM_DELIVERED_CONTEXT",
                )

    citation_support = None
    if (
        usable_gold
        and item.answerable is True
        and item.execution == Execution.SUCCESS
        and item.refused is False
        and item.citations is not None
    ):
        if all(f.support_options for f in item.requirements):
            citation_support = all(
                any(set(op) <= set(item.citations) for op in f.support_options)
                for f in item.requirements
            )
            if not citation_support and Cause.CITATION_MISMATCH not in checks:
                add(
                    Cause.CITATION_MISMATCH,
                    Status.CONFIRMED if not item.citations else Status.SUSPECTED,
                    item.citation_evidence_ids,
                    () if not item.citations else ("alternative_citation_support_review",),
                    "NO_CITATIONS"
                    if not item.citations
                    else "GOLD_SUPPORT_SET_MISSING_ALTERNATIVE_UNREVIEWED",
                )
        else:
            missing.add("fact_citation_binding")

    rerank = traces.get(Stage.RERANK)
    if usable_gold and item.answerable is True and retrieval and rerank:
        if any(_support(retrieval, f) is True and _support(rerank, f) is False for f in facts):
            add(
                Cause.RANKING_LOSS,
                Status.CONFIRMED,
                retrieval.evidence_ids + rerank.evidence_ids,
                basis="RETRIEVED_FACT_LOST_DURING_RERANK",
                affected_stage=Stage.RERANK,
            )
        if context and any(
            _support(rerank, f, selected=True) is True and _support(context, f) is False
            for f in facts
        ):
            add(
                Cause.CONTEXT_LOSS,
                Status.CONFIRMED,
                rerank.evidence_ids + context.evidence_ids,
                basis="RERANK_SELECTED_SUPPORT_MISSING_IN_CONTEXT",
            )
    g = item.grade
    if usable_gold and item.execution == Execution.SUCCESS:
        observation = item.response_evidence_ids + item.gold_evidence_ids
        if item.answerable is False:
            add(
                Cause.CORRECT_REFUSAL if item.refused else Cause.UNANSWERABLE_ANSWER,
                Status.CONFIRMED,
                observation,
                basis="VERIFIED_ANSWERABILITY_AND_OBSERVED_REFUSAL_STATE",
            )
        elif item.answerable is True and item.refused:
            add(
                Cause.FALSE_REFUSAL,
                Status.CONFIRMED,
                observation,
                basis="ANSWERABLE_ITEM_REFUSED_NOT_A_RETRIEVAL_ROOT_CAUSE",
            )
        elif g is not None:
            has_context = bool(facts) and all(_support(context, f) is True for f in facts)
            if g.facts_covered < g.facts_total:
                check = checks.get(Cause.FACT_OMISSION)
                if check is None or check.verdict != "PASS":
                    add(
                        Cause.FACT_OMISSION,
                        Status.CONFIRMED if has_context else Status.SUSPECTED,
                        item.grade_evidence_ids + (context.evidence_ids if has_context else ()),
                        () if has_context else ("delivered_context_fact_support",),
                        "GRADER_OBSERVED_MISSING_FACTS_CONTEXT_COVERAGE_SEPARATE",
                    )
            if (
                g.value_match is False
                and not any(
                    f.diagnostic_status == Status.CONFIRMED
                    and f.affected_pipeline_stage == Stage.GENERATION
                    for f in findings.values()
                )
                and Cause.INTERPRETATION_ERROR not in checks
            ):
                add(
                    Cause.INTERPRETATION_ERROR,
                    Status.SUSPECTED,
                    item.grade_evidence_ids,
                    ("semantic_response_review",)
                    if has_context
                    else ("delivered_context_fact_support", "semantic_response_review"),
                    "WRONG_VALUE_IS_NOT_PROOF_OF_NUMERIC_OR_MODEL_ROOT_CAUSE",
                )
            if (
                g.evidence_ok is False
                and citation_support is not True
                and Cause.CITATION_MISMATCH not in checks
            ):
                add(
                    Cause.CITATION_MISMATCH,
                    Status.SUSPECTED,
                    item.grade_evidence_ids,
                    ("actual_citations_and_fact_support",),
                    "STRICT_SET_MISMATCH_NOT_PROOF_OF_UNSUPPORTED_ALTERNATIVE",
                )
            if g.outcome == Outcome.REVIEW_REQUIRED:
                add(
                    Cause.CAUSE_UNRESOLVED,
                    Status.REVIEW_REQUIRED,
                    item.grade_evidence_ids,
                    ("semantic_response_review",),
                    "GRADER_REVIEW_REQUIRED",
                )
            if (
                g.outcome == Outcome.CORRECT
                and (g.evidence_ok is True or citation_support is True)
                and not any(f.is_error for f in findings.values())
            ):
                add(
                    Cause.CORRECT,
                    Status.CONFIRMED,
                    item.grade_evidence_ids,
                    basis="CORRECT_WITHIN_VERIFIED_GRADING_SCOPE",
                )
    elif item.execution in {Execution.SUCCESS, Execution.UNKNOWN} and not usable_gold:
        add(
            Cause.REFUSAL_UNDETERMINED,
            Status.REVIEW_REQUIRED,
            item.response_evidence_ids,
            ("verified_answerability",),
            "REFUSAL_CORRECTNESS_UNDECIDABLE",
        )

    confirmed = [
        f.category
        for f in findings.values()
        if f.is_error and f.diagnostic_status == Status.CONFIRMED
    ]
    suspected = [
        f.category
        for f in findings.values()
        if f.is_error and f.diagnostic_status == Status.SUSPECTED
    ]
    if len(confirmed) > 1:
        add(
            Cause.CAUSE_UNRESOLVED,
            Status.REVIEW_REQUIRED,
            absent=("causal_precedence_review",),
            basis="MULTIPLE_OBSERVATIONS_NO_PROVEN_ROOT",
        )
    if not findings:
        add(
            Cause.EVIDENCE_MISSING,
            Status.INSUFFICIENT_EVIDENCE,
            absent=tuple(sorted(missing | {"response_or_grade_observation"})),
            basis="NO_ADMISSIBLE_DIAGNOSIS",
        )
    elif suspected and not confirmed:
        add(
            Cause.EVIDENCE_MISSING,
            Status.INSUFFICIENT_EVIDENCE,
            absent=tuple(sorted(missing)),
            basis="OBSERVED_SYMPTOM_ROOT_NOT_OBSERVED",
        )
    review = any(
        f.diagnostic_status != Status.CONFIRMED and f.diagnostic_status != Status.NOT_APPLICABLE
        for f in findings.values()
    )
    if any(f.diagnostic_status == Status.REVIEW_REQUIRED for f in findings.values()):
        status = Status.REVIEW_REQUIRED
    elif suspected:
        status = Status.INSUFFICIENT_EVIDENCE if missing else Status.SUSPECTED
    elif confirmed or any(f.diagnostic_status == Status.CONFIRMED for f in findings.values()):
        status = Status.CONFIRMED
    elif item.execution == Execution.NOT_RUN:
        status = Status.NOT_APPLICABLE
    else:
        status = Status.INSUFFICIENT_EVIDENCE
    all_findings = tuple(sorted(findings.values(), key=lambda f: f.category.value))
    categories = tuple(f.category for f in all_findings if f.is_error)
    primary = confirmed[0] if len(confirmed) == 1 else None
    owners = tuple(sorted({POLICIES[c].owner for c in confirmed})) or ("REVIEW_REQUIRED",)
    return Diagnosis(
        item.run_id,
        item.qid,
        item.round_index,
        g.outcome.value if g is not None else "NOT_GRADED",
        ("refused" if item.refused else "answered")
        if item.execution == Execution.SUCCESS
        else item.execution.value,
        categories,
        primary,
        tuple(c for c in categories if c != primary),
        status,
        "HIGH" if status == Status.CONFIRMED else "UNDETERMINED",
        tuple(sorted({e for f in all_findings for e in f.supporting_evidence})),
        tuple(sorted(missing)),
        tuple(sorted({f.affected_pipeline_stage for f in all_findings}, key=lambda s: s.value)),
        tuple(dict.fromkeys(f.recommended_action for f in all_findings)),
        owners,
        review,
        all_findings,
    )


def summarize_diagnostics(items):
    rows = tuple(items)
    keys = [(r.run_id, r.round_index, r.qid) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate_diagnosis_key")
    confirmed, suspected = Counter(), Counter()
    error_items, suspected_items = set(), set()
    for key, row in zip(keys, rows, strict=True):
        for f in row.findings:
            if not f.is_error:
                continue
            if f.diagnostic_status == Status.CONFIRMED:
                confirmed[f.category.value] += 1
                error_items.add(key)
            elif f.diagnostic_status == Status.SUSPECTED:
                suspected[f.category.value] += 1
                suspected_items.add(key)
    return {
        "diagnosed_items": len(rows),
        "confirmed_error_items": len(error_items),
        "suspected_error_items": len(suspected_items),
        "confirmed_cause_counts": dict(confirmed),
        "suspected_cause_counts": dict(suspected),
        "review_required_items": sum(r.review_required for r in rows),
        "disclaimer": "원인별 건수는 복수 원인 때문에 문항 수와 다름. 개선 제안은 효과 검증이 아님.",
    }


def format_review_check(result, evidence_ids):
    """Bridge STEP5 format validation; unknown policy stays review-required."""
    from .diagnostic_contracts import ReviewCheck
    from .format_checks import FormatResult

    if not isinstance(result, FormatResult) or (
        result.ok is not None and type(result.ok) is not bool
    ):
        raise ValueError("format_result_required")
    verdict = "UNKNOWN" if result.ok is None else "PASS" if result.ok else "FAIL"
    return ReviewCheck(
        Cause.FORMAT_VIOLATION,
        verdict,
        tuple(evidence_ids),
        Status.REVIEW_REQUIRED if result.ok is None else Status.CONFIRMED,
    )
