"""Request-local observations of selection and exact generation input (metadata only)."""

from __future__ import annotations

import hashlib

from brag.generate.prompt import normalize_text
from brag.schemas import Chunk, PipelineResult

from .execution import Capture, current_capture


def record_selection(chunks: list[Chunk]) -> None:
    cap = current_capture()
    if cap is not None:
        cap.selected_chunks = tuple(chunks)
        cap.selected_ids = tuple(c.chunk_id for c in chunks)


def record_generation(chunks: list[Chunk], prompt: str) -> None:
    cap = current_capture()
    if cap is None:
        return
    cap.prompt_hashes.append(hashlib.sha256(prompt.encode()).hexdigest())
    # Our current default/compact/B2 formatter normalizes body whitespace only.
    # If a future formatter transforms bodies differently, don't claim delivery.
    actual = tuple(c.model_copy(update={"text": normalize_text(c.text)}) for c in chunks)
    cap.delivered = actual if all(c.text in prompt for c in actual) else None


def finalize_capture(cap: Capture, result: PipelineResult, structural=None) -> dict:
    """Never serialize Chunk bodies, requirement answers, prompts or backend errors."""

    def hashes(chunks):
        return (
            None
            if chunks is None
            else {c.chunk_id: hashlib.sha256(c.text.encode()).hexdigest() for c in chunks}
        )

    requirements = []
    for req in cap.plan.requirements if cap.plan else ():
        linked = {
            cid
            for event in cap.events
            if event.requirement_id == req.requirement_id
            for _, ids in event.stages
            for cid in ids
        }
        supplied = tuple(c for c in cap.delivered or () if c.chunk_id in linked)
        check = None
        if structural is not None and supplied:
            try:
                check = structural(req, supplied)
            except Exception:
                pass
        requirements.append(
            {
                "id": req.requirement_id,
                "models": req.models,
                "attributes": req.attributes,
                "constraints": req.constraints,
                "units": req.units,
                "operator": req.operator,
                "state": "UNKNOWN",  # structural coverage is NOT semantic truth
                "structural_state": check.state if check else "unknown",
                "structural_reason": check.reason
                if check
                else "provenance_or_verifier_unavailable",
                "witness_ids": check.witness_ids if check else (),
            }
        )
    return {
        "requirements": requirements,
        "queries": [
            {
                "query_id": e.query_id,
                "requirement_id": e.requirement_id,
                "query": e.query,
                "status": e.status,
                "stages": {stage.value: list(ids) for stage, ids in e.stages},
                "error_type": e.error,
            }
            for e in cap.events
        ],
        "selected_ids": cap.selected_ids,
        "selected_body_sha256": hashes(cap.selected_chunks),
        "delivered_ids": None
        if cap.delivered is None
        else tuple(c.chunk_id for c in cap.delivered),
        "delivered_body_sha256": hashes(cap.delivered),
        "prompt_sha256": cap.prompt_hashes,
        "citations": tuple(result.citations),
        "semantic_binding": "PR138_DESCRIBE_STRUCTURAL_ONLY_SEMANTICS_UNKNOWN",
        "compression_loss": "UNKNOWN",
    }
