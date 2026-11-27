"""Thin semantic-result adapter. Common parser/evaluator owns all matching logic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from brag.schemas import Chunk

from .requirements import Requirement, State
from .tracking import Check, checked


@dataclass(frozen=True)
class SemanticEvidence:
    requirement_id: str
    models: tuple[str, ...]
    attributes: tuple[str, ...]
    subattributes: tuple[str, ...]
    values: tuple[str, ...]
    conditions: tuple[str, ...]
    units: tuple[str, ...]
    polarity: str
    scope_verified: bool
    witness_ids: tuple[str, ...]
    state: State = State.UNKNOWN
    reason: str = "common_semantics_unverified"


def semantic_adapter(evaluate: Callable[[Requirement, tuple[Chunk, ...]], SemanticEvidence]):
    """Accept an explicit common semantic verdict, never selector SATISFIED/TRUE.

    Caller binds the engine's clause/cells to requirement IDs. FALSE may be a
    valid answer ('explicitly unsupported'), so no TRUE/FALSE auto-conversion.
    Values/polarity/conditions/units stay in the common contract, not a new parser.
    """

    def verify(req: Requirement, chunks: tuple[Chunk, ...]) -> Check:
        result = evaluate(req, chunks)
        if (
            result.requirement_id != req.requirement_id
            or not result.scope_verified
            or set(result.models) != set(req.models)
            or result.attributes != req.attributes
            or result.subattributes != req.subattributes
            or result.conditions != req.constraints
            or result.units != req.units
            or result.polarity not in ("positive", "negative", "neutral")
        ):
            return Check(reason="common_binding_mismatch_or_unknown")
        return checked(
            Check(result.state, result.reason, result.witness_ids),
            tuple(c.chunk_id for c in chunks),
        )

    return verify
