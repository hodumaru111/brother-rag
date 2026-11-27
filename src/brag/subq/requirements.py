"""Internal diagnostic DTOs; core Chunk/Hit/PipelineResult contracts stay unchanged."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from brag.models import in_scope_codes


class State(StrEnum):
    SUPPORTED = "supported"
    MISSING = "missing"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"


class Kind(StrEnum):
    SINGLE = "single"
    COMPOUND = "compound"
    COMPARISON = "comparison"
    CONDITIONS = "conditions"
    PROCEDURE = "procedure"
    EXCEPTION = "exception"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Requirement:
    requirement_id: str
    text: str
    models: tuple[str, ...]
    attributes: tuple[str, ...] = ()
    kind: Kind = Kind.UNKNOWN
    constraints: tuple[str, ...] = ()
    subattributes: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    operator: str = "UNKNOWN"  # supplied by common parser; no local AND/OR inference


@dataclass(frozen=True)
class Plan:
    question: str
    requirements: tuple[Requirement, ...]
    source: str
    unresolved: tuple[str, ...] = ()


class Describe(Protocol):
    """Future common matcher: only verified attributes/constraints; no guessing."""

    def __call__(self, requirement: Requirement) -> Requirement: ...


def build_plan(question: str, queries: list[str] | None, describe: Describe | None = None) -> Plan:
    """Consume decompose()[0] exactly once; never call a model or split wording.

    Search rewrites are not guaranteed to exhaust all user requirements. Unknown
    matcher metadata remains unknown; models absent from a subquery aren't inherited.
    """
    unresolved = ["rewrite_completeness_unverified"]
    if queries is None:
        texts, source = [question], "original_only"
        unresolved.append("decomposition_unavailable")
    else:
        if not queries or queries[0] != question or any(not q.strip() for q in queries):
            raise ValueError("expected decompose output: [original question, ...]")
        texts, source = queries[1:] or [question], "decompose"
    requirements = []
    for i, text in enumerate(texts):
        req = Requirement(f"sq-{i + 1}", text, tuple(in_scope_codes(text)))
        if describe is not None:
            described = describe(req)
            if (described.requirement_id, described.text, described.models) != (
                req.requirement_id,
                req.text,
                req.models,
            ):
                raise ValueError("matcher must preserve identity, text and extracted models")
            req = described
        requirements.append(req)
    return Plan(question, tuple(requirements), source, tuple(unresolved))
