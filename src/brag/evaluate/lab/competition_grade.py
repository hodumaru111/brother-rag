"""Existing mechanical fact coverage + diagnostic engine, never an official score."""

from __future__ import annotations

from dataclasses import asdict

from brag.schemas import Grade as SharedGrade

from .contracts import ErrorType, Grade, Outcome
from .corpus import DOCUMENT_IDS
from .diagnostic_contracts import (
    DiagnosticInput,
    EvidencePointer,
    Execution,
    FactRequirement,
    Stage,
)
from .diagnostic_sets import fact_coverage
from .diagnostics import diagnose


def reference(doc, page):
    reverse = {v: k for k, v in DOCUMENT_IDS.items()}
    return f"{reverse.get(doc, doc)}#p{page}"


def score(row, response, *, run_id, round_index, scope):
    item = row["item"]
    status = response["status"]
    citations = sorted(
        {reference(x["document_id"], x["page"]) for x in response.get("evidence", [])}
    )
    expected = {reference(x["document_id"], x["page"]) for x in item["gold_evidence"]}
    refused = response.get("abstained")
    failure = status not in {"answered", "insufficient_evidence"}
    facts = row["facts"]
    if failure:
        answer = 0.0
        outcome = Outcome.TIMEOUT if status == "timeout" else Outcome.ERROR
        err = ErrorType.TIMEOUT if status == "timeout" else ErrorType.EXECUTION_ERROR
        coverage = {"score": 0, "matches": [False] * len(facts), "status": "EXECUTION_FAILURE"}
    elif not item["answerable"]:
        answer = 1.0 if refused else 0.0
        outcome = Outcome.CORRECT if refused else Outcome.WRONG
        err = None if refused else ErrorType.UNSUPPORTED_ANSWER
        coverage = {"score": answer, "matches": [], "status": "GOLD_ANSWERABILITY_STATE"}
    elif refused:
        answer, outcome, err = 0.0, Outcome.WRONG, ErrorType.FALSE_REFUSAL
        coverage = {"score": 0, "matches": [False] * len(facts), "status": "FALSE_ABSTENTION"}
    else:
        coverage = fact_coverage(response["answer"], [f["text"] for f in facts])
        answer, outcome, err = coverage["score"], Outcome.REVIEW_REQUIRED, ErrorType.REVIEW_REQUIRED
    support = [any(set(option) <= set(citations) for option in f["support_options"]) for f in facts]
    strict = (
        None
        if not item["answerable"]
        else bool(not failure and not refused and expected <= set(citations))
    )
    supported = (
        None
        if not item["answerable"]
        else (0.0 if failure or refused else sum(support) / len(support))
    )
    matches = coverage.get("matches") or [False] * len(facts)
    grade = Grade(
        item["qid"],
        round_index,
        outcome,
        err,
        "none" if failure else "refused" if refused else "answered",
        None,
        sum(matches),
        len(facts),
        strict,
        coverage["status"],
    )
    pointers = (
        EvidencePointer("gold", Stage.GOLD, "approved-exam", "team_review_binding"),
        EvidencePointer(
            "response", Stage.GENERATION, "results.sqlite", "observed_adapter_response"
        ),
        EvidencePointer("grade", Stage.GENERATION, "results.sqlite", "mechanical_fact_coverage"),
        EvidencePointer("exec", Stage.EXECUTION, "results.sqlite", "observed_execution_status"),
        EvidencePointer("usage", Stage.USAGE, "budget.sqlite", "request_boundary_ledger"),
        EvidencePointer("citation", Stage.CITATION, "results.sqlite", "observed_document_page"),
    )
    execution = (
        Execution.TIMEOUT
        if status == "timeout"
        else Execution.API_ERROR
        if failure
        else Execution.SUCCESS
    )
    diag = DiagnosticInput(
        run_id=run_id,
        qid=item["qid"],
        round_index=round_index,
        origin="synthetic_fixture" if scope == "SYNTHETIC_FIXTURE" else "approved_non_hidden",
        gold_verified=True,
        answerable=item["answerable"],
        requirements=tuple(
            FactRequirement(f["fact_id"], tuple(tuple(o) for o in f["support_options"]))
            for f in facts
        ),
        execution=execution,
        refused=None if failure else refused,
        grade=grade,
        evidence=pointers,
        grade_evidence_ids=("grade",),
        gold_evidence_ids=("gold",),
        response_evidence_ids=() if failure else ("response",),
        execution_evidence_ids=("exec",),
        citations=None if failure else tuple(citations),
        citation_evidence_ids=() if failure else ("citation",),
        usage_complete=response.get("usage_complete"),
        usage_evidence_ids=("usage",),
    )
    diagnosis = asdict(diagnose(diag))
    shared = (
        None
        if answer is None
        else SharedGrade(
            run_id=run_id,
            qid=item["qid"],
            answer_score=answer,
            evidence_score=supported,
            grader="LOCAL_HEURISTIC_NOT_OFFICIAL",
            note=coverage["status"],
        ).model_dump(mode="json")
    )
    return {
        "answer_proxy": answer,
        "strict_gold_evidence": strict,
        "fact_page_coverage_proxy": supported,
        "fact_matches": matches,
        "fact_support_options_matched": support,
        "correct_refusal": not failure and not item["answerable"] and refused,
        "false_refusal": not failure and item["answerable"] and refused,
        "failed": failure,
        "grade": asdict(grade),
        "shared_grade": shared,
        "diagnosis": diagnosis,
        "semantic_correctness": "HUMAN_REVIEW_REQUIRED",
        "source_supported_evidence": "PAGE_COVERAGE_ONLY_NOT_SEMANTIC_VERDICT",
        "causal_trace": "NOT_OBSERVED",
    }


def summarize(records, planned):
    result = {
        "planned": planned,
        "completed": len(records),
        "not_run": planned - len(records),
        "official_score": None,
        "token_efficiency_adjusted_score": None,
        "policy": "SELF_DIAGNOSTIC_HEURISTIC",
        "groups": {},
    }
    groups = sorted({(x["configuration"], x["round"]) for x in records})
    for config, round_index in groups:
        group = [x for x in records if (x["configuration"], x["round"]) == (config, round_index)]
        answered = [x for x in group if x["item"]["answerable"]]

        def average(values):
            return (
                None if not values or any(x is None for x in values) else sum(values) / len(values)
            )

        result["groups"][f"{config}:round{round_index}"] = {
            "completed": len(group),
            "answer_proxy": average([x["score"]["answer_proxy"] for x in group]),
            "strict_gold_evidence": average(
                [float(x["score"]["strict_gold_evidence"]) for x in answered]
            ),
            "failures": sum(x["score"]["failed"] for x in group),
            "correct_refusals": sum(x["score"]["correct_refusal"] for x in group),
            "false_refusals": sum(x["score"]["false_refusal"] for x in group),
            "unknown_usage": sum(not x["response"].get("usage_complete") for x in group),
        }
    return result
