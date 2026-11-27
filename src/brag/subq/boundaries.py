"""Separate observable boundary losses from unverified semantic losses."""

from collections.abc import Callable
from dataclasses import dataclass

from brag.schemas import PipelineResult

from .completeness import AnswerVerifier, diagnose
from .execution import Capture
from .requirements import State
from .tracking import EvidenceTrace


@dataclass(frozen=True)
class BoundaryDiagnosis:
    requirement_id: str
    state: str
    reason: str


def diagnose_boundaries(
    capture: Capture,
    traces: tuple[EvidenceTrace, ...],
    result: PipelineResult,
    answer_verifier: AnswerVerifier | None = None,
    compression_verifier: Callable[[EvidenceTrace, tuple], State] | None = None,
) -> tuple[BoundaryDiagnosis, ...]:
    """Compression loss requires actual delivered text AND a semantic verifier.

    'search_empty'/'selection_excluded' report boundary observations only, not
    proof that the complete corpus lacks the requested fact.
    """
    context_ids = (
        tuple(c.chunk_id for c in capture.delivered) if capture.delivered is not None else ()
    )
    answers = diagnose(traces, result, context_ids, answer_verifier)
    out = []
    for trace, answer in zip(traces, answers.requirements, strict=True):
        events = [e for e in capture.events if e.requirement_id == trace.requirement.requirement_id]
        state, reason = "unknown", "insufficient_boundary_or_semantic_trace"
        if events and all(e.status == "failed" for e in events):
            state, reason = "search_failed", "actual_query_attempt_failed"
        elif events and all(e.status == "empty" for e in events):
            state, reason = "search_empty", "actual_query_returned_no_candidates"
        elif (
            trace.check.state == State.SUPPORTED
            and capture.selected_ids is not None
            and not set(trace.check.witness_ids) <= set(capture.selected_ids)
        ):
            state, reason = "selection_excluded", "verified_witness_not_selected"
        elif trace.check.state == State.SUPPORTED and capture.delivered is not None:
            delivered_state = State.UNKNOWN
            if compression_verifier is not None:
                try:
                    delivered_state = compression_verifier(trace, capture.delivered)
                except Exception:
                    pass
            if delivered_state in (State.CONFLICT, State.MISSING):
                state, reason = "compression_loss", "semantic_loss_in_actual_delivered_context"
            elif delivered_state == State.SUPPORTED and answer.answer.state == State.MISSING:
                state, reason = "answer_omission", answer.answer.reason
            elif delivered_state == State.SUPPORTED and answer.answer.state == State.CONFLICT:
                state, reason = "answer_contradiction", answer.answer.reason
        out.append(BoundaryDiagnosis(trace.requirement.requirement_id, state, reason))
    return tuple(out)
