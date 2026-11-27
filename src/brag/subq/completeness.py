"""Optional ESG hints and answer diagnostics; never generate, repair or edit answers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from brag.schemas import PipelineResult

from .requirements import Plan, State
from .tracking import Check, EvidenceTrace, checked


@dataclass(frozen=True)
class AnswerCheck:
    state: State = State.UNKNOWN
    reason: str = "answer_verifier_unavailable"
    witness_ids: tuple[str, ...] = ()
    answer_span: str | None = None


class AnswerVerifier(Protocol):
    """Shared semantic verifier, not a substring-based answer grader."""

    def __call__(self, trace: EvidenceTrace, result: PipelineResult) -> AnswerCheck: ...


@dataclass(frozen=True)
class Completeness:
    requirement_id: str
    evidence_state: State
    answer: AnswerCheck


@dataclass(frozen=True)
class Diagnosis:
    requirements: tuple[Completeness, ...]
    out_of_context_citations: tuple[str, ...]
    completeness: State = State.UNKNOWN
    # Intentionally never claim global completeness: rewrite exhaustiveness isn't proven.


def diagnose(
    traces: tuple[EvidenceTrace, ...],
    result: PipelineResult,
    context_ids: tuple[str, ...],
    verifier: AnswerVerifier | None = None,
) -> Diagnosis:
    out = []
    for trace in traces:
        verdict = AnswerCheck()
        if trace.check.state == State.SUPPORTED:
            if not result.answer.strip():
                verdict = AnswerCheck(State.MISSING, "empty_answer", trace.check.witness_ids)
            elif verifier is not None:
                try:
                    candidate = verifier(trace, result)
                    base = checked(
                        Check(candidate.state, candidate.reason, candidate.witness_ids),
                        trace.available_ids,
                    )
                    if base.state in (State.SUPPORTED, State.CONFLICT) and (
                        not candidate.answer_span or candidate.answer_span not in result.answer
                    ):
                        verdict = AnswerCheck(reason="invalid_answer_span")
                    elif base.state == State.UNKNOWN:
                        verdict = AnswerCheck(reason=base.reason)
                    else:
                        verdict = candidate
                except Exception:
                    verdict = AnswerCheck(reason="answer_verifier_failed")
        else:
            verdict = AnswerCheck(reason="requirement_evidence_unverified")
        out.append(Completeness(trace.requirement.requirement_id, trace.check.state, verdict))
    invalid = tuple(dict.fromkeys(c for c in result.citations if c not in context_ids))
    return Diagnosis(tuple(out), invalid)


def render_subq(plan: Plan, *, enabled: bool = False) -> str:
    """Return optional additive hint, without changing original input or context.

    No facts, inferred attribute matches, evidence bodies or answers are injected.
    Caller explicitly opts in. No automatic regeneration or sufficiency assertion.
    """
    if (
        not enabled
        or plan.source != "decompose"
        or (len(plan.requirements) == 1 and plan.requirements[0].text == plan.question)
    ):
        return ""
    lines = [
        "[기존 하위 질문 확인 목록]",
        "각 항목을 별도로 확인하고, 근거가 불명확한 부분은 확인 불가로 구분하세요.",
        "이 목록만으로 원질문의 모든 조건이 포함되거나 근거가 충분하다고 판단하지 마세요.",
    ]
    lines.extend(f"{req.requirement_id}: {req.text}" for req in plan.requirements)
    return "\n".join(lines)
