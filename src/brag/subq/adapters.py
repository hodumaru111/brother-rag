"""Loss-aware adapters for already-saved PipelineResult records."""

from dataclasses import replace

from brag.schemas import PipelineResult

from .requirements import Plan, build_plan


def from_result(question: str, result: PipelineResult) -> Plan:
    """Read pipeline's ` | ` serialization; mark lost boundary/provenance information.

    Never zip subquery_ranked against these fragments: failed queries were removed
    before legacy lists were recorded. No trace mapping can be recovered safely.
    """
    if not result.rewritten_query:
        return build_plan(question, None)
    fragments = result.rewritten_query.split(" | ")
    if any(not text.strip() for text in fragments):
        return replace(build_plan(question, None), unresolved=("malformed_serialized_rewrite",))
    plan = build_plan(question, [question, *fragments])
    return replace(
        plan,
        source="serialized_rewrite",
        unresolved=(
            *plan.unresolved,
            "serialized_boundaries_unverified",
            "query_provenance_unavailable",
        ),
    )
