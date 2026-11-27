"""Provenance-only tracking, with injectable semantic verification (no ranking)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from brag.schemas import Chunk, RetrievalHit

from .requirements import Plan, Requirement, State


@dataclass(frozen=True)
class QuerySource:
    """Explicit successful query identity, supplied by the retrieval caller."""

    requirement_id: str
    query: str
    chunk_ids: tuple[str, ...]


@dataclass(frozen=True)
class Check:
    state: State = State.UNKNOWN
    reason: str = "semantic_verifier_unavailable"
    witness_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceTrace:
    requirement: Requirement
    linked_ids: tuple[str, ...]
    available_ids: tuple[str, ...]
    unavailable_ids: tuple[str, ...]
    check: Check
    unresolved: tuple[str, ...]


class EvidenceVerifier(Protocol):
    def __call__(self, requirement: Requirement, chunks: tuple[Chunk, ...]) -> Check: ...


def checked(verdict: Check, allowed_ids: tuple[str, ...]) -> Check:
    """Positive/negative semantic claims must carry inspectable local witnesses."""
    if verdict.state != State.UNKNOWN and (
        not verdict.reason.strip()
        or not verdict.witness_ids
        or not set(verdict.witness_ids) <= set(allowed_ids)
    ):
        return Check(reason="invalid_verifier_witness")
    return verdict


def trace_evidence(
    plan: Plan,
    hits: list[RetrievalHit],
    chunks: list[Chunk],
    sources: tuple[QuerySource, ...] = (),
    verifier: EvidenceVerifier | None = None,
) -> tuple[EvidenceTrace, ...]:
    """Only explicit query sources link evidence; score values are never inspected.

    Chunks are in-memory inputs, not copied into diagnostics. The verifier receives
    only linked candidates present in BOTH hits and the supplied context chunks.
    Missing provenance/body is UNKNOWN, never proof of absent document evidence.
    """
    reqs = {r.requirement_id: r for r in plan.requirements}
    by_req: dict[str, QuerySource] = {}
    for source in sources:
        req = reqs.get(source.requirement_id)
        if req is None or req.text != source.query or source.requirement_id in by_req:
            raise ValueError("source requires unique, exact requirement ID and query")
        by_req[source.requirement_id] = source
    hit_ids = {h.chunk_id for h in hits}
    bodies = {c.chunk_id: c for c in chunks}
    if len(bodies) != len(chunks):
        raise ValueError("duplicate context chunk IDs")
    out = []
    for req in plan.requirements:
        source = by_req.get(req.requirement_id)
        linked = tuple(dict.fromkeys(source.chunk_ids)) if source else ()
        available = tuple(cid for cid in linked if cid in hit_ids and cid in bodies)
        unavailable = tuple(cid for cid in linked if cid not in available)
        unresolved = []
        if source is None:
            unresolved.append("query_provenance_unavailable")
        if unavailable:
            unresolved.append("candidate_not_in_supplied_context")
        if not available:
            unresolved.append("no_verifiable_local_evidence")
        verdict = Check()
        if verifier is not None and available:
            try:
                verdict = checked(verifier(req, tuple(bodies[cid] for cid in available)), available)
            except Exception:
                verdict = Check(reason="semantic_verifier_failed")
        witness_models = {
            model
            for cid in verdict.witness_ids
            if cid in bodies
            for model in bodies[cid].applicable_models
        }
        if verdict.state != State.UNKNOWN and not set(req.models) <= witness_models:
            verdict = Check(reason="witness_model_scope_incomplete")
        out.append(EvidenceTrace(req, linked, available, unavailable, verdict, tuple(unresolved)))
    return tuple(out)
