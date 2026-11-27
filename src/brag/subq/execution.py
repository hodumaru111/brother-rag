"""Opt-in actual search observation; no shared pipeline or module monkeypatches."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from brag.pipeline import RagPipeline
from brag.schemas import Chunk, RetrievalHit, Stage

from .requirements import Plan, build_plan
from .tracking import QuerySource


@dataclass(frozen=True)
class QueryEvent:
    query_id: str
    requirement_id: str
    query: str
    status: str
    stages: tuple[tuple[Stage, tuple[str, ...]], ...] = ()
    error: str | None = None


@dataclass
class Capture:
    plan: Plan | None = None
    events: list[QueryEvent] = field(default_factory=list)
    selected_ids: tuple[str, ...] | None = None
    delivered: tuple[Chunk, ...] | None = None
    citations: tuple[str, ...] | None = None
    selected_chunks: tuple[Chunk, ...] | None = None
    prompt_hashes: list[str] = field(default_factory=list)
    _queries: tuple[str, ...] = ()
    _index: int = 0
    _owner: object | None = None

    def sources(self, stage: Stage) -> tuple[QuerySource, ...]:
        return tuple(
            QuerySource(e.requirement_id, e.query, ids)
            for e in self.events
            if e.status != "failed" and e.requirement_id != "root"
            for s, ids in e.stages
            if s == stage
        )

    def context(
        self,
        *,
        selected_ids: tuple[str, ...],
        delivered: tuple[Chunk, ...] | None,
        citations: tuple[str, ...] | None = None,
    ) -> None:
        """Caller supplies actual post-compression generation input, NOT raw chunks."""
        self.selected_ids, self.delivered, self.citations = selected_ids, delivered, citations

    def membership(self, chunk_id: str) -> dict[str, bool | None]:
        return {
            "selected": None if self.selected_ids is None else chunk_id in self.selected_ids,
            "generation_input": None
            if self.delivered is None
            else any(c.chunk_id == chunk_id for c in self.delivered),
            "cited": None if self.citations is None else chunk_id in self.citations,
        }


_ACTIVE: ContextVar[Capture | None] = ContextVar("subq_capture", default=None)


@contextmanager
def capture_queries(*, enabled: bool = False) -> Iterator[Capture]:
    capture = Capture()
    token = _ACTIVE.set(capture if enabled else None)
    try:
        yield capture
    finally:
        _ACTIVE.reset(token)


def current_capture() -> Capture | None:
    return _ACTIVE.get()


class ObservedPipeline(RagPipeline):
    """Drop-in opt-in subclass. Disabled path delegates unchanged to RagPipeline.

    Capture only _search invocations made during the real _search_queries call;
    the attempt ordinal is assigned BEFORE execution, including failures/duplicates.
    No LLM calls, query reruns or legacy positional zip. Requires the integration
    caller to choose this class; importing it does not install any hook.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._subq_describe = None
        self._subq_structural = None
        store = getattr(getattr(self, "selector", None), "facts", None)
        if store is None:
            store = getattr(getattr(self, "reasoner", None), "facts", None)
        if store is not None and self.cfg.get("optimization", {}).get("subq", {}).get(
            "enabled", False
        ):
            from brag.reason.describe import make_describe, make_verifier

            self._subq_describe = make_describe(store)
            self._subq_structural = make_verifier(store)

    def bind_subq_verifiers(self, *, evidence=None, answer=None):
        # Explicit semantic callbacks remain distinct from structural coverage.
        self._subq_evidence_verifier, self._subq_answer_verifier = evidence, answer

    def answer(self, question, deadline, trace=None):
        if not self.cfg.get("optimization", {}).get("subq", {}).get("enabled", False):
            return super().answer(question, deadline, trace)
        # Created inside the actual worker, so answer_with_timeout thread boundaries
        # cannot lose caller ContextVars. All state is request-local.
        from .instrumentation import finalize_capture

        with capture_queries(enabled=True) as cap:
            result = super().answer(question, deadline, trace)
            cap.citations = tuple(result.citations)
            if trace is not None:
                trace["subq"] = finalize_capture(cap, result, structural=self._subq_structural)
            return result

    def _search_queries(self, queries, models, tr=None):
        cap = _ACTIVE.get()
        if cap is None:
            return super()._search_queries(queries, models, tr)
        if cap._owner is not None or cap.events:
            raise ValueError("use a fresh capture for each search batch")
        cap.plan = build_plan(queries[0], queries, describe=self._subq_describe)
        cap._queries, cap._index, cap._owner = tuple(queries), 0, self
        try:
            return super()._search_queries(queries, models, tr)
        finally:
            # Preserve registered queries that weren't reached after an original-query failure.
            for index in range(cap._index, len(cap._queries)):
                rid = f"sq-{index}" if index else "sq-1"
                cap.events.append(
                    QueryEvent(f"query-{index}", rid, cap._queries[index], "not_attempted")
                )
            cap._owner = None

    def _search(self, question: str, models: list[str]) -> dict[Stage, list[RetrievalHit]]:
        cap = _ACTIVE.get()
        if cap is None or cap._owner is not self:
            return super()._search(question, models)
        index = cap._index
        cap._index += 1
        if index >= len(cap._queries) or question != cap._queries[index]:
            raise ValueError("search invocation differs from registered query batch")
        rid = f"sq-{index}" if index else ("sq-1" if len(cap._queries) == 1 else "root")
        qid = f"query-{index}"
        try:
            stages = super()._search(question, models)
        except Exception as exc:
            cap.events.append(QueryEvent(qid, rid, question, "failed", error=type(exc).__name__))
            raise
        snapshots = tuple(
            (stage, tuple(dict.fromkeys(h.chunk_id for h in hits)))
            for stage, hits in stages.items()
        )
        cap.events.append(
            QueryEvent(
                qid, rid, question, "success" if stages.get(self.stage) else "empty", snapshots
            )
        )
        return stages
