"""Synthetic diagnostics only. No actual Gold approval, RAG or provider calls."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab.contracts import AdapterResponse, Grade, Outcome
from brag.evaluate.lab.diagnostic_contracts import (
    POLICIES,
    Cause,
    DiagnosticInput,
    EvidencePointer,
    Execution,
    FactRequirement,
    FactSupport,
    ReviewCheck,
    Stage,
    StageTrace,
)
from brag.evaluate.lab.diagnostic_contracts import (
    DiagnosticStatus as Status,
)
from brag.evaluate.lab.diagnostic_export import (
    diagnose_mock_export,
    inputs_from_mock_export,
    write_diagnostic_sidecar,
)
from brag.evaluate.lab.diagnostics import diagnose, summarize_diagnostics
from brag.evaluate.lab.format_checks import FormatSpec, check_format


def example(
    *,
    outcome=Outcome.CORRECT,
    covered=2,
    value=True,
    evidence_ok=True,
    answerable=True,
    verified=True,
    execution=Execution.SUCCESS,
    refused=False,
    grade=True,
):
    requirements = (
        (FactRequirement("f1", (("A",),)), FactRequirement("f2", (("B",), ("C",))))
        if answerable
        else ()
    )
    pointers = tuple(
        EvidencePointer(s.value, s, f"synthetic:{s.value}", "synthetic_comparison") for s in Stage
    )
    pointers += (EvidencePointer("grade", Stage.GENERATION, "synthetic:grade", "synthetic_grader"),)
    failed = execution != Execution.SUCCESS
    g = (
        Grade(
            "q-1",
            1,
            outcome,
            None,
            "none" if failed else "refused" if refused else "answered",
            None if failed else value,
            0 if failed or not answerable else covered,
            len(requirements),
            None if failed else evidence_ok,
            "synthetic",
        )
        if grade
        else None
    )
    return DiagnosticInput(
        "synthetic-test",
        "q-1",
        1,
        "synthetic_fixture",
        verified,
        answerable,
        requirements,
        execution,
        refused=None if failed else refused,
        grade=g,
        evidence=pointers,
        grade_evidence_ids=("grade",) if grade else (),
        response_evidence_ids=("generation",) if not failed else (),
        gold_evidence_ids=("gold",),
        execution_evidence_ids=("execution",),
    )


def trace(
    stage, *, support=(True, True), refs=("A", "B"), complete=True, selected=None, cutoff=None
):
    rows = tuple(
        FactSupport(
            f"f{i + 1}",
            v,
            ((refs[i],),) if v is True else (),
            (stage.value,) if v is not None else (),
        )
        for i, v in enumerate(support)
    )
    return StageTrace(stage, complete, refs, rows, (stage.value,), selected, cutoff)


def categories(row):
    return {f.category: f.diagnostic_status for f in row.findings}


def test_correct_not_error():
    row = diagnose(example())
    assert categories(row) == {Cause.CORRECT: Status.CONFIRMED}
    assert not row.error_categories and not row.review_required
    assert summarize_diagnostics((row,))["confirmed_error_items"] == 0


def test_correct_refusal_not_hallucination():
    row = diagnose(example(answerable=False, refused=True))
    assert categories(row) == {Cause.CORRECT_REFUSAL: Status.CONFIRMED}
    assert not row.error_categories
    assert summarize_diagnostics((row,))["confirmed_error_items"] == 0


@pytest.mark.parametrize(
    "answerable,refused,cause",
    [(True, True, Cause.FALSE_REFUSAL), (False, False, Cause.UNANSWERABLE_ANSWER)],
)
def test_refusal_policy(answerable, refused, cause):
    row = diagnose(example(outcome=Outcome.WRONG, answerable=answerable, refused=refused))
    assert categories(row)[cause] == Status.CONFIRMED
    assert Cause.UNSUPPORTED_CLAIM not in categories(row)


@pytest.mark.parametrize(
    "cause",
    [
        Cause.GOLD_ANSWER_ERROR,
        Cause.GOLD_PAGE_ERROR,
        Cause.GOLD_MODEL_SCOPE_ERROR,
        Cause.QUESTION_AMBIGUOUS,
        Cause.CRITERIA_UNCLEAR,
        Cause.ANSWERABILITY_ERROR,
        Cause.SOURCE_MISSING,
        Cause.PDF_EXTRACTION_ERROR,
        Cause.TABLE_STRUCTURE_LOSS,
        Cause.FOOTNOTE_SPLIT,
        Cause.CHUNK_BOUNDARY_LOSS,
        Cause.HIERARCHY_LOSS,
        Cause.MODEL_METADATA_ERROR,
        Cause.RETRIEVAL_MODEL_CONFUSION,
        Cause.MODEL_FILTER_ERROR,
        Cause.GENERATION_MODEL_CONFUSION,
        Cause.NUMERIC_UNIT_ERROR,
        Cause.CONDITION_IGNORED,
        Cause.STEP_ORDER_ERROR,
        Cause.UNSUPPORTED_CLAIM,
        Cause.CITATION_MISMATCH,
        Cause.FORMAT_VIOLATION,
    ],
)
def test_provenanced_semantic_checks(cause):
    stage = POLICIES[cause].stage
    item = replace(example(), checks=(ReviewCheck(cause, "FAIL", (stage.value,)),))
    if cause == Cause.CITATION_MISMATCH:
        item = replace(item, citations=("WRONG-PAGE",), citation_evidence_ids=("citation",))
    if stage == Stage.GENERATION:
        item = replace(item, traces=(trace(Stage.CONTEXT),))
    if stage == Stage.RETRIEVAL:
        item = replace(item, traces=(trace(Stage.RETRIEVAL),))
    row = diagnose(item)
    assert categories(row)[cause] == Status.CONFIRMED
    assert row.primary_error == cause
    if stage in {Stage.GOLD, Stage.SOURCE, Stage.CHUNK}:
        assert Cause.RETRIEVAL_MISS not in categories(row)
        assert Cause.INTERPRETATION_ERROR not in categories(row)


def test_gold_error_suspends_answer_judgment():
    item = replace(
        example(outcome=Outcome.WRONG, value=False),
        checks=(ReviewCheck(Cause.GOLD_ANSWER_ERROR, "FAIL", ("gold",)),),
    )
    row = diagnose(item)
    assert Cause.GOLD_PENDING in categories(row)
    assert Cause.INTERPRETATION_ERROR not in categories(row)
    assert row.diagnostic_status == Status.REVIEW_REQUIRED


@pytest.mark.parametrize("verified", [False])
def test_pending_gold_no_answer_error(verified):
    item = replace(
        example(outcome=Outcome.WRONG, value=False, verified=verified),
        checks=(ReviewCheck(Cause.NUMERIC_UNIT_ERROR, "FAIL", ("generation",)),),
    )
    row = diagnose(item)
    assert categories(row)[Cause.NUMERIC_UNIT_ERROR] == Status.REVIEW_REQUIRED
    assert row.primary_error is None and row.suggested_owner == ("REVIEW_REQUIRED",)


def test_complete_retrieval_miss():
    item = replace(example(), traces=(trace(Stage.RETRIEVAL, support=(False, False), refs=()),))
    row = diagnose(item)
    assert categories(row)[Cause.RETRIEVAL_MISS] == Status.CONFIRMED
    assert Cause.CONTEXT_LOSS not in categories(row)


def test_partial_multi_evidence():
    item = replace(example(), traces=(trace(Stage.RETRIEVAL, support=(True, False)),))
    row = diagnose(item)
    assert categories(row)[Cause.MULTI_EVIDENCE_MISSING] == Status.CONFIRMED
    assert Cause.RETRIEVAL_MISS not in categories(row)


def test_partial_snapshot_is_not_absence():
    row = diagnose(
        replace(
            example(outcome=Outcome.WRONG, value=False),
            traces=(trace(Stage.RETRIEVAL, support=(False, False), refs=(), complete=False),),
        )
    )
    assert Cause.RETRIEVAL_MISS not in categories(row)
    assert "retrieval_complete_snapshot" in row.missing_evidence


def test_page_presence_is_not_fact_presence():
    item = replace(
        example(outcome=Outcome.WRONG, value=False),
        traces=(StageTrace(Stage.CONTEXT, True, ("A", "B"), (), ("context",)),),
    )
    row = diagnose(item)
    assert categories(row)[Cause.INTERPRETATION_ERROR] == Status.SUSPECTED
    assert "context_fact_support_review" in row.missing_evidence


def test_ranking_loss_needs_actual_selection():
    t = StageTrace(
        Stage.RETRIEVAL,
        True,
        ("Z", "A", "B"),
        (
            FactSupport("f1", True, (("A",),), ("retrieval",)),
            FactSupport("f2", True, (("B",),), ("retrieval",)),
        ),
        ("retrieval",),
        ("Z",),
        1,
    )
    row = diagnose(replace(example(), traces=(t,)))
    assert categories(row)[Cause.RANKING_LOSS] == Status.CONFIRMED
    assert Cause.RANKING_LOSS not in categories(
        diagnose(replace(example(), traces=(replace(t, selected_references=None),)))
    )
    # doc_coverage may restore facts below the raw cutoff.
    assert Cause.RANKING_LOSS not in categories(
        diagnose(replace(example(), traces=(replace(t, selected_references=("A", "B")),)))
    )


def test_context_loss_no_automatic_generation_blame():
    retrieval = trace(Stage.RETRIEVAL, selected=("A", "B"))
    context = trace(Stage.CONTEXT, support=(False, False), refs=())
    row = diagnose(replace(example(), traces=(retrieval, context)))
    assert categories(row)[Cause.CONTEXT_LOSS] == Status.CONFIRMED
    assert Cause.INTERPRETATION_ERROR not in categories(row)


def test_candidates_not_actual_selected_context():
    retrieval = trace(Stage.RETRIEVAL)
    context = trace(Stage.CONTEXT, support=(False, False), refs=())
    row = diagnose(
        replace(example(outcome=Outcome.WRONG, value=False), traces=(retrieval, context))
    )
    assert Cause.CONTEXT_LOSS not in categories(row)
    assert "actual_selected_references" in row.missing_evidence


@pytest.mark.parametrize(
    "has_context,status", [(False, Status.SUSPECTED), (True, Status.CONFIRMED)]
)
def test_partial_facts_are_not_automatic_generation_root(has_context, status):
    item = example(outcome=Outcome.PARTIAL, covered=1)
    if has_context:
        item = replace(item, traces=(trace(Stage.CONTEXT),))
    row = diagnose(item)
    assert categories(row)[Cause.FACT_OMISSION] == status
    assert (row.primary_error == Cause.FACT_OMISSION) is has_context


def test_alternative_support_does_not_mean_retrieval_error():
    t = trace(Stage.RETRIEVAL, refs=("ALT1", "ALT2"), selected=("ALT1", "ALT2"))
    row = diagnose(replace(example(), traces=(t,)))
    assert Cause.RETRIEVAL_MISS not in categories(row)


def test_and_or_support_not_flattened():
    t = StageTrace(
        Stage.RETRIEVAL,
        True,
        ("A", "B", "C"),
        (
            FactSupport("f1", True, (("A", "B"), ("C",)), ("retrieval",)),
            FactSupport("f2", True, (("C",),), ("retrieval",)),
        ),
        ("retrieval",),
        ("C",),
        1,
    )
    row = diagnose(replace(example(), traces=(t, trace(Stage.CONTEXT))))
    assert Cause.RANKING_LOSS not in categories(row)


def test_strict_mismatch_is_not_unsupported_citation_proof():
    row = diagnose(example(evidence_ok=False))
    assert categories(row)[Cause.CITATION_MISMATCH] == Status.SUSPECTED
    assert row.primary_error is None


@pytest.mark.parametrize(
    "execution,cause",
    [
        (Execution.TIMEOUT, Cause.TIMEOUT),
        (Execution.API_ERROR, Cause.API_ERROR),
        (Execution.MISSING, Cause.MISSING_RESPONSE),
        (Execution.PARSE_ERROR, Cause.RESPONSE_PARSE_ERROR),
        (Execution.INTERRUPTED, Cause.INTERRUPTED),
    ],
)
def test_execution_errors(execution, cause):
    outcome = Outcome.TIMEOUT if execution == Execution.TIMEOUT else Outcome.ERROR
    row = diagnose(example(outcome=outcome, execution=execution))
    assert categories(row)[cause] == Status.CONFIRMED
    assert Cause.INTERPRETATION_ERROR not in categories(row)


def test_unclassified_system_error_not_assumed_api():
    row = diagnose(example(outcome=Outcome.ERROR, execution=Execution.UNKNOWN))
    assert categories(row)[Cause.EXECUTION_ERROR] == Status.CONFIRMED
    assert Cause.API_ERROR not in categories(row)


def test_usage_unknown_is_not_zero_or_missing():
    assert Cause.USAGE_MISSING not in categories(diagnose(example()))
    row = diagnose(replace(example(), usage_complete=False, usage_evidence_ids=("usage",)))
    assert categories(row)[Cause.USAGE_MISSING] == Status.CONFIRMED


def test_multiple_causes_and_item_count():
    item = replace(
        example(),
        checks=(
            ReviewCheck(Cause.NUMERIC_UNIT_ERROR, "FAIL", ("generation",)),
            ReviewCheck(Cause.CITATION_MISMATCH, "FAIL", ("citation",)),
        ),
    )
    item = replace(
        item,
        traces=(trace(Stage.CONTEXT),),
        citations=("WRONG-PAGE",),
        citation_evidence_ids=("citation",),
    )
    row = diagnose(item)
    summary = summarize_diagnostics((row,))
    assert row.primary_error is None and len(row.contributing_errors) == 2
    assert summary["confirmed_error_items"] == 1
    assert sum(summary["confirmed_cause_counts"].values()) == 2
    assert row.review_required and "causal_precedence_review" in row.missing_evidence
    with pytest.raises(ValueError, match="duplicate"):
        summarize_diagnostics((row, row))


def test_no_observations_no_invented_trace():
    item = replace(
        example(grade=False, execution=Execution.UNKNOWN),
        response_evidence_ids=(),
        execution_evidence_ids=(),
    )
    row = diagnose(item)
    assert categories(row)[Cause.EVIDENCE_MISSING] == Status.INSUFFICIENT_EVIDENCE
    assert row.primary_error is None and "retrieval_trace" in row.missing_evidence


def test_unknown_check_and_suspected_check():
    item = replace(example(), checks=(ReviewCheck(Cause.TABLE_STRUCTURE_LOSS, "UNKNOWN", ()),))
    assert categories(diagnose(item))[Cause.TABLE_STRUCTURE_LOSS] == Status.REVIEW_REQUIRED
    item = replace(
        item,
        checks=(ReviewCheck(Cause.TABLE_STRUCTURE_LOSS, "FAIL", ("chunk",), Status.SUSPECTED),),
    )
    assert categories(diagnose(item))[Cause.TABLE_STRUCTURE_LOSS] == Status.SUSPECTED


def test_not_run_not_error():
    row = diagnose(example(execution=Execution.NOT_RUN, grade=False))
    assert categories(row)[Cause.NOT_RUN] == Status.NOT_APPLICABLE
    assert not row.error_categories


@pytest.mark.parametrize(
    "change",
    [
        {"round_index": True},
        {"round_index": -1},
        {"origin": "official_hidden"},
        {"gold_verified": 1},
        {"refused": 1},
        {"execution": "success"},
        {"usage_complete": False},
        {"grade_evidence_ids": ("not-recorded",)},
        {"traces": []},
        {
            "grade": Grade(
                "different-qid", 1, Outcome.WRONG, None, "answered", False, 0, 2, False, ""
            )
        },
    ],
)
def test_invalid_input(change):
    with pytest.raises(ValueError):
        diagnose(replace(example(), **change))


def test_bad_fact_proof_and_duplicate_stages():
    bad = trace(Stage.CONTEXT)
    bad = replace(bad, facts=(replace(bad.facts[0], supporting_options=(("NOT_IN_CONTEXT",),)),))
    with pytest.raises(ValueError):
        diagnose(replace(example(), traces=(bad,)))
    with pytest.raises(ValueError):
        diagnose(replace(example(), traces=(trace(Stage.CONTEXT), trace(Stage.CONTEXT))))


def test_format_validator_reuse():
    result = check_format("not JSON", FormatSpec("json"))
    assert result.ok is False
    check = ReviewCheck(Cause.FORMAT_VIOLATION, "FAIL", ("format",))
    assert (
        categories(diagnose(replace(example(), checks=(check,))))[Cause.FORMAT_VIOLATION]
        == Status.CONFIRMED
    )


def test_old_engine_export_to_new_diagnostics(tmp_path):
    from brag.evaluate.lab.config import LabConfig
    from brag.evaluate.lab.contracts import PublicQuestion
    from brag.evaluate.lab.engine import start_run
    from brag.evaluate.lab.export import read_verified_export

    class Adapter:
        name = "synthetic-test"
        version = "1"
        is_mock = True
        seen = []

        def answer(self, q, attempt):
            assert isinstance(q, PublicQuestion)
            self.seen.append(set(asdict(q)))
            return AdapterResponse(refused=True)

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    adapter = Adapter()
    result = start_run(
        LabConfig("diagnostic-integration"), adapter=adapter, repo_root=root, emit=lambda _: None
    )
    before = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in result.out_dir.iterdir()
        if p.is_file()
    }
    snapshot = read_verified_export(result.out_dir)
    rows = diagnose_mock_export(snapshot)
    assert len(rows) == 30 and all(r.diagnostic_policy_version == "diagnostic-1" for r in rows)
    assert all(keys == {"qid", "question", "round_index"} for keys in adapter.seen)
    raw = json.dumps([asdict(r) for r in rows])
    assert '"expected_value"' not in raw and '"answer":' not in raw and '"question":' not in raw
    dest = tmp_path / "diagnostics"
    manifest = write_diagnostic_sidecar(snapshot, rows, dest, source_dir=result.out_dir)
    assert manifest["state"] == "complete"
    summary = json.loads((dest / "diagnostic_summary.json").read_text("utf-8"))
    assert summary["diagnosed_items"] == 30
    assert summary["legacy_error_analysis"]["inferred_causes"] == "not_assessed"
    after = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in result.out_dir.iterdir()
        if p.is_file()
    }
    assert before == after
    with pytest.raises(FileExistsError):
        write_diagnostic_sidecar(snapshot, rows, dest, source_dir=result.out_dir)
    with pytest.raises(ValueError, match="outside"):
        write_diagnostic_sidecar(snapshot, rows, result.out_dir / "bad", source_dir=result.out_dir)
    with pytest.raises(ValueError):
        write_diagnostic_sidecar(snapshot, rows[:1], tmp_path / "short", source_dir=result.out_dir)
    assert all(not i.traces for i in inputs_from_mock_export(snapshot))
    # Citation IDs are absent in the legacy response export. Never reconstruct from Gold.
    assert all(
        "actual_citations_and_fact_support" in r.missing_evidence
        for r in rows
        if Cause.CITATION_MISMATCH in categories(r)
    )


def test_bridge_rejects_real_and_stale(tmp_path):
    from brag.evaluate.lab.export import VerifiedExport

    raw = {"mock": False, "adapter": "real", "real_usage": {"api_calls": 1}}
    snapshot = VerifiedExport(
        {"state": "complete"}, {"run_manifest.json": json.dumps(raw).encode()}, "current"
    )
    with pytest.raises(ValueError, match="synthetic_only"):
        diagnose_mock_export(snapshot)
    with pytest.raises(ValueError, match="stale"):
        diagnose_mock_export(replace(snapshot, freshness="stale"))


def test_reviewed_generation_symptom_needs_delivered_context():
    item = replace(
        example(), checks=(ReviewCheck(Cause.NUMERIC_UNIT_ERROR, "FAIL", ("generation",)),)
    )
    row = diagnose(item)
    assert categories(row)[Cause.NUMERIC_UNIT_ERROR] == Status.SUSPECTED
    assert row.primary_error is None
    assert row.suggested_owner == ("REVIEW_REQUIRED",)


def test_reviewed_retrieval_symptom_needs_actual_trace():
    item = replace(
        example(), checks=(ReviewCheck(Cause.MODEL_FILTER_ERROR, "FAIL", ("retrieval",)),)
    )
    assert categories(diagnose(item))[Cause.MODEL_FILTER_ERROR] == Status.REVIEW_REQUIRED


def test_manual_check_cannot_override_computed_execution_or_retrieval():
    item = replace(example(), checks=(ReviewCheck(Cause.RETRIEVAL_MISS, "FAIL", ("retrieval",)),))
    with pytest.raises(ValueError):
        diagnose(item)


def test_nonconfirmed_status_is_preserved():
    item = replace(
        example(),
        checks=(ReviewCheck(Cause.NUMERIC_UNIT_ERROR, "FAIL", ("generation",), Status.SUSPECTED),),
        traces=(trace(Stage.CONTEXT),),
    )
    assert categories(diagnose(item))[Cause.NUMERIC_UNIT_ERROR] == Status.SUSPECTED


def test_diagnostic_input_does_not_mutate_adapter_or_grade():
    item = example(outcome=Outcome.PARTIAL, covered=1)
    before = asdict(item)
    diagnose(item)
    assert asdict(item) == before


def test_taxonomy_complete_and_quality_not_probability():
    assert set(Cause) == set(POLICIES)
    row = diagnose(example())
    assert row.confidence_level == "HIGH"
    assert all(f.confidence_level in {"HIGH", "LOW", "UNDETERMINED"} for f in row.findings)


@pytest.mark.parametrize(
    "citations,expected",
    [(("A", "C"), None), (("A", "ALT"), Status.SUSPECTED), ((), Status.CONFIRMED)],
)
def test_actual_citations_and_approved_or_alternatives(citations, expected):
    item = replace(
        example(evidence_ok=False), citations=citations, citation_evidence_ids=("citation",)
    )
    found = categories(diagnose(item))
    if expected is None:
        assert Cause.CITATION_MISMATCH not in found
    else:
        assert found[Cause.CITATION_MISMATCH] == expected


@pytest.mark.parametrize(
    "ok,status", [(True, None), (False, Status.CONFIRMED), (None, Status.REVIEW_REQUIRED)]
)
def test_format_result_bridge_preserves_unknown_policy(ok, status):
    from brag.evaluate.lab.diagnostics import format_review_check
    from brag.evaluate.lab.format_checks import FormatResult

    check = format_review_check(FormatResult(ok), ("format",))
    found = categories(diagnose(replace(example(), checks=(check,))))
    if status is None:
        assert Cause.FORMAT_VIOLATION not in found
    else:
        assert found[Cause.FORMAT_VIOLATION] == status
