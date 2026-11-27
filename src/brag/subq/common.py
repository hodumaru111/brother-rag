"""Structural F4 selector bridge. No imports/hooks into Claude's evolving modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .requirements import Requirement, State
from .tracking import Check


class SelectorRequirementLike(Protocol):
    model: str
    clause: str
    state: str
    chunk_ids: list[str]
    status: str


@dataclass(frozen=True)
class SelectorObservation:
    requirement_id: str
    model: str
    attribute: str
    engine_state: str
    context_status: str
    fact_source_ids: tuple[str, ...]
    check: Check


def observe_selector(req: Requirement, row: SelectorRequirementLike) -> SelectorObservation:
    """Caller supplies explicit identity binding; never match by words/position.

    F4 TRUE/FALSE concern a clause, SATISFIED concerns context presence. Neither
    establishes complete semantic evidence or retrieval-query provenance. In
    particular FALSE is not automatically CONTRADICTED: an explicit 'unsupported'
    answer can correctly satisfy a feature-support question.
    """
    if row.model not in req.models:
        reason = "selector_model_not_bound"
    else:
        reason = "selector_presence_is_not_semantic_verification"
    return SelectorObservation(
        req.requirement_id,
        row.model,
        row.clause,
        row.state,
        row.status,
        tuple(row.chunk_ids),
        Check(State.UNKNOWN, reason),
    )
