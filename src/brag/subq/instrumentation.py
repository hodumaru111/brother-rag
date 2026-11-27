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


def finalize_capture(cap: Capture, result: PipelineResult) -> dict:
    """Never serialize Chunk bodies, requirement answers, prompts or backend errors."""

    def hashes(chunks):
        return (
            None
            if chunks is None
            else {c.chunk_id: hashlib.sha256(c.text.encode()).hexdigest() for c in chunks}
        )

    return {
        "requirements": []
        if cap.plan is None
        else [
            {"id": r.requirement_id, "models": r.models, "state": "UNKNOWN"}
            for r in cap.plan.requirements
        ],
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
        "semantic_binding": "PENDING_FINAL_PR138_CONTRACT",
        "compression_loss": "UNKNOWN",
    }
