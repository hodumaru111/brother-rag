"""Synthetic contract tests, not printer specification/Gold fixtures."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from brag.schemas import Chunk, PipelineResult, RetrievalHit, Status
from brag.subq.adapters import from_result
from brag.subq.completeness import AnswerCheck, diagnose, render_subq
from brag.subq.requirements import Kind, State, build_plan
from brag.subq.tracking import Check, QuerySource, trace_evidence


def chunk(seq=1):
    return Chunk(
        chunk_id=f"inkjet_ko:p0001:{seq:04d}",
        document_id="inkjet_ko",
        document_type="inkjet_manual",
        applicable_models=["DCP-T730DW"],
        model_tag_source="section",
        title="Synthetic",
        page_start=1,
        page_end=1,
        source_url="",
        version="test",
        collected_at=datetime.now(UTC),
        text="Synthetic content",
    )


def hit(c, score=0.0):
    return RetrievalHit(
        chunk_id=c.chunk_id,
        document_id=c.document_id,
        page_start=1,
        page_end=1,
        applicable_models=c.applicable_models,
        rank=1,
        score=score,
    )


def setup_trace(verifier=None):
    plan = build_plan("parent", ["parent", "first requirement", "second requirement"])
    c = chunk()
    sources = (QuerySource("sq-1", "first requirement", (c.chunk_id,)),)
    return trace_evidence(plan, [hit(c)], [c], sources, verifier)


def verified(req, chunks):
    # Fake externally verified verdict: exercises contracts, not semantic matching.
    return Check(State.SUPPORTED, "external test verifier", (chunks[0].chunk_id,))


@pytest.mark.parametrize("queries", [[], ["different"], ["parent", " "]])
def test_invalid_decompose(queries):
    with pytest.raises(ValueError):
        build_plan("parent", queries)


def test_single_question_and_no_hint():
    plan = build_plan("parent", ["parent"])
    assert len(plan.requirements) == 1
    assert render_subq(plan, enabled=True) == ""
    assert plan.requirements[0].kind == Kind.UNKNOWN


@pytest.mark.parametrize("kind", list(Kind))
def test_matcher_is_injected_for_all_question_types(kind):
    plan = build_plan(
        "parent",
        ["parent", "requirement"],
        lambda r: replace(
            r, kind=kind, attributes=("verified attribute",), constraints=("verified condition",)
        ),
    )
    assert plan.requirements[0].kind == kind


def test_multiple_models_and_no_inheritance():
    plan = build_plan("DCP-T730DW MFC-T930DW", ["DCP-T730DW MFC-T930DW", "DCP-T730DW", "procedure"])
    assert plan.requirements[0].models == ("DCP-T730DW",)
    assert plan.requirements[1].models == ()


def test_matcher_cannot_change_identity():
    with pytest.raises(ValueError):
        build_plan("parent", ["parent"], lambda r: replace(r, requirement_id="other"))


def test_no_provenance_no_fabricated_links():
    plan = build_plan("parent", ["parent", "Synthetic content"])
    c = chunk()
    trace = trace_evidence(plan, [hit(c)], [c], verifier=verified)[0]
    assert trace.linked_ids == ()
    assert trace.check.state == State.UNKNOWN


def test_one_subquestion_cannot_satisfy_another():
    traces = setup_trace(verified)
    assert traces[0].check.state == State.SUPPORTED
    assert traces[1].check.state == State.UNKNOWN


def test_keyword_overlap_is_not_support():
    assert setup_trace()[0].check.state == State.UNKNOWN


def test_incorrect_attribute_can_remain_unknown():
    traces = setup_trace(lambda r, cs: Check(reason="attribute mismatch"))
    assert traces[0].check.state == State.UNKNOWN


@pytest.mark.parametrize("score", [-999.0, 0.0, 1000000.0])
def test_score_range_irrelevant_and_input_unchanged(score):
    plan = build_plan("parent", ["parent"])
    c = chunk()
    hits = [hit(c, score)]
    before = hits[0].model_dump()
    trace_evidence(plan, hits, [c], (QuerySource("sq-1", "parent", (c.chunk_id,)),), verified)
    assert hits[0].model_dump() == before


def test_partial_context_and_missing_body_are_unknown():
    plan = build_plan("parent", ["parent"])
    c = chunk()
    trace = trace_evidence(
        plan, [hit(c)], [], (QuerySource("sq-1", "parent", (c.chunk_id,)),), verified
    )[0]
    assert trace.unavailable_ids == (c.chunk_id,)
    assert trace.check.state == State.UNKNOWN


@pytest.mark.parametrize(
    "source", [QuerySource("bad", "first requirement", ()), QuerySource("sq-1", "other query", ())]
)
def test_source_identity_validation(source):
    plan = build_plan("parent", ["parent", "first requirement"])
    with pytest.raises(ValueError):
        trace_evidence(plan, [], [], (source,))


def test_invalid_witness_cannot_claim_support():
    traces = setup_trace(lambda r, cs: Check(State.SUPPORTED, "invalid", ("foreign",)))
    assert traces[0].check.state == State.UNKNOWN


def test_verifier_failure_is_unknown():
    def broken(r, cs):
        raise RuntimeError("unavailable")

    assert setup_trace(broken)[0].check.state == State.UNKNOWN


def test_empty_answer_has_only_local_omission():
    result = PipelineResult(status=Status.GENERATION_ERROR)
    diag = diagnose(setup_trace(verified), result, ())
    assert diag.requirements[0].answer.state == State.MISSING
    assert diag.requirements[1].answer.state == State.UNKNOWN
    assert diag.completeness == State.UNKNOWN


def test_nonempty_answer_without_verifier_is_unknown():
    result = PipelineResult(status=Status.ANSWERED, answer="first requirement")
    assert diagnose(setup_trace(verified), result, ()).requirements[0].answer.state == State.UNKNOWN


@pytest.mark.parametrize("state", [State.SUPPORTED, State.MISSING, State.CONFLICT])
def test_injected_answer_verifier(state):
    traces = setup_trace(verified)
    result = PipelineResult(status=Status.ANSWERED, answer="test response")
    before = result.model_dump()

    def verifier(t, r):
        return AnswerCheck(state, "external semantic verifier", t.available_ids, "test response")

    diag = diagnose(traces, result, traces[0].available_ids, verifier)
    assert diag.requirements[0].answer.state == state
    assert diag.requirements[1].answer.state == State.UNKNOWN
    assert result.model_dump() == before


def test_invalid_answer_span_and_citation_diagnostics():
    result = PipelineResult(status=Status.ANSWERED, answer="response", citations=["foreign"])

    def verifier(t, r):
        return AnswerCheck(State.CONFLICT, "external", t.available_ids, "absent")

    diag = diagnose(setup_trace(verified), result, (), verifier)
    assert diag.requirements[0].answer.state == State.UNKNOWN
    assert diag.out_of_context_citations == ("foreign",)


def test_hint_is_opt_in_and_request_local():
    plan = build_plan("parent", ["parent", "one", "two"])
    assert render_subq(plan) == ""
    assert "sq-2: two" in render_subq(plan, enabled=True)
    assert "two" not in render_subq(build_plan("separate", ["separate"]), enabled=True)


def test_legacy_serialization_never_fabricates_query_provenance():
    result = PipelineResult(status=Status.ANSWERED, rewritten_query="one | two")
    plan = from_result("parent", result)
    assert "serialized_boundaries_unverified" in plan.unresolved
    assert all(t.check.state == State.UNKNOWN for t in trace_evidence(plan, [], []))
    assert render_subq(plan, enabled=True) == ""
