"""Actual pipeline search calls with fake retrieval; never loads a model."""

from dataclasses import replace

import pytest
from test_pipeline import C1, STORE, FakeRetriever, Q, _cfg, _hit

from brag.generate.llm import FakeBackend, LLMClient
from brag.schemas import PipelineResult, Stage, Status
from brag.subq.boundaries import diagnose_boundaries
from brag.subq.completeness import AnswerCheck
from brag.subq.execution import Capture, ObservedPipeline, capture_queries
from brag.subq.requirements import State, build_plan
from brag.subq.semantic import SemanticEvidence, semantic_adapter
from brag.subq.tracking import Check, QuerySource, trace_evidence


class Retrieval(FakeRetriever):
    def search(self, query, models, top_k):
        if query == "fail":
            raise RuntimeError("synthetic")
        if query == "empty":
            return []
        return super().search(query, models, top_k)


def pipe():
    cfg = _cfg()
    p = ObservedPipeline(
        cfg, retriever=Retrieval(), store=STORE, llm=LLMClient(cfg, backend=FakeBackend([]))
    )
    p.rewrite = {"max_hits": 20}
    return p


def test_attempt_identity_failure_empty_and_duplicates():
    p = pipe()
    with capture_queries(enabled=True) as cap:
        result = p._search_queries([Q, "repeat", "fail", "empty", "repeat"], [])
    assert [e.query_id for e in cap.events] == [f"query-{i}" for i in range(5)]
    assert [e.status for e in cap.events] == ["success", "success", "failed", "empty", "success"]
    assert [s.requirement_id for s in cap.sources(Stage.VECTOR)] == ["sq-1", "sq-3", "sq-4"]
    assert len(result[Stage.VECTOR]) == 2  # same candidates merged once
    assert cap.membership(C1.chunk_id) == {
        "selected": None,
        "generation_input": None,
        "cited": None,
    }


def test_disabled_equivalence_and_no_extra_searches():
    plain, observed = pipe(), pipe()
    expected = plain._search_queries([Q, "repeat"], [])
    with capture_queries() as cap:
        actual = observed._search_queries([Q, "repeat"], [])
    assert actual == expected and cap.events == []
    assert len(plain.retriever.calls) == len(observed.retriever.calls)


def test_original_failure_retained_and_exception_preserved():
    with capture_queries(enabled=True) as cap, pytest.raises(RuntimeError):
        pipe()._search_queries(["fail", "other"], [])
    assert cap.events[0].status == "failed"


def test_context_and_citation_membership_is_explicit():
    cap = Capture()
    cap.context(selected_ids=(C1.chunk_id,), delivered=(C1,), citations=())
    assert cap.membership(C1.chunk_id) == {
        "selected": True,
        "generation_input": True,
        "cited": False,
    }


def fixture():
    plan = build_plan(Q, [Q])
    req = plan.requirements[0]
    evidence = SemanticEvidence(
        req.requirement_id,
        req.models,
        (),
        (),
        ("synthetic",),
        (),
        (),
        "positive",
        True,
        (C1.chunk_id,),
        State.SUPPORTED,
        "verified",
    )
    return plan, evidence


@pytest.mark.parametrize(
    "field,value",
    [
        ("models", ("HL-L2464DW",)),
        ("conditions", ("different",)),
        ("units", ("other",)),
        ("scope_verified", False),
        ("state", State.UNKNOWN),
        ("witness_ids", ("foreign",)),
    ],
)
def test_semantic_adapter_rejects_mixed_or_unknown_contract(field, value):
    plan, evidence = fixture()
    check = semantic_adapter(lambda r, cs: replace(evidence, **{field: value}))(
        plan.requirements[0], (C1,)
    )
    assert check.state == State.UNKNOWN


def traces():
    plan, _ = fixture()
    return trace_evidence(
        plan,
        [_hit(C1, 1)],
        [C1],
        (QuerySource("sq-1", Q, (C1.chunk_id,)),),
        lambda r, cs: Check(State.SUPPORTED, "test verified", (C1.chunk_id,)),
    )


@pytest.mark.parametrize(
    "stage",
    [
        "unknown",
        "selection_excluded",
        "compression_loss",
        "answer_omission",
        "answer_contradiction",
    ],
)
def test_boundary_diagnoses_require_actual_context(stage):
    cap = Capture()
    result = PipelineResult(status=Status.ANSWERED, answer="synthetic")
    if stage == "selection_excluded":
        cap.selected_ids = ()
    elif stage != "unknown":
        cap.context(selected_ids=(C1.chunk_id,), delivered=(C1,))

    def answer(t, r):
        return AnswerCheck(
            State.CONFLICT if stage == "answer_contradiction" else State.MISSING,
            "verified test",
            (C1.chunk_id,),
            "synthetic",
        )

    state = State.MISSING if stage == "compression_loss" else State.SUPPORTED
    diagnosed = diagnose_boundaries(cap, traces(), result, answer, lambda t, cs: state)
    assert diagnosed[0].state == stage


def test_no_delivered_context_never_confirms_compression_loss():
    cap = Capture(selected_ids=(C1.chunk_id,))
    result = PipelineResult(status=Status.ANSWERED, answer="synthetic")
    assert (
        diagnose_boundaries(
            cap, traces(), result, compression_verifier=lambda t, cs: State.MISSING
        )[0].state
        == "unknown"
    )


def test_unattempted_queries_after_original_failure_stay_explicit():
    with capture_queries(enabled=True) as cap, pytest.raises(RuntimeError):
        pipe()._search_queries(["fail", "later", "later"], [])
    assert [e.status for e in cap.events] == ["failed", "not_attempted", "not_attempted"]
    assert [e.query_id for e in cap.events] == ["query-0", "query-1", "query-2"]
    assert not cap.sources(Stage.VECTOR)


def test_context_scope_does_not_leak_to_next_request():
    p = pipe()
    with capture_queries(enabled=True) as first:
        p._search_queries([Q], [])
    with capture_queries() as second:
        p._search_queries([Q], [])
    assert len(first.events) == 1 and second.events == []
