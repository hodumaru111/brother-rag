"""LLM reranking validates candidate identity and preserves billed attempts."""

import json
from datetime import UTC, datetime

import pytest

from brag.config import load_config
from brag.generate.llm import FakeBackend, LLMClient
from brag.retrieve.llm_rerank import LLMReranker, RerankError, parse_ranked_ids
from brag.runtime import Deadline
from brag.schemas import Chunk, DocumentType, RetrievalHit


def _candidate(sequence: int) -> tuple[Chunk, RetrievalHit]:
    chunk_id = f"inkjet_ko:p0001:{sequence:04d}"
    chunk = Chunk(
        chunk_id=chunk_id,
        document_id="inkjet_ko",
        document_type=DocumentType.INKJET_MANUAL,
        applicable_models=["DCP-T830DW"],
        model_tag_source="document",
        title="Test section",
        page_start=1,
        page_end=1,
        source_url="https://example.invalid/manual",
        version="test",
        collected_at=datetime(2026, 11, 23, tzinfo=UTC),
        text=f"Candidate {sequence}: paper jam procedure",
    )
    hit = RetrievalHit(
        chunk_id=chunk_id,
        rank=sequence,
        score=0.5,
        document_id="inkjet_ko",
        page_start=1,
        page_end=1,
        applicable_models=["DCP-T830DW"],
    )
    return chunk, hit


def _reranker() -> LLMReranker:
    return LLMReranker(
        candidate_k=2,
        top_n=2,
        snippet_chars=100,
        min_remaining_s=0,
    )


def _client(replies: list[str | Exception]) -> tuple[LLMClient, FakeBackend]:
    backend = FakeBackend(replies)
    return LLMClient(load_config("configs/base.yaml"), backend=backend), backend


def test_parse_reorders_only_existing_candidates() -> None:
    response = json.dumps({"chunk_ids": ["b", "a"]})
    assert parse_ranked_ids(response, ["a", "b"]) == ["b", "a"]


@pytest.mark.parametrize(
    "response",
    [
        "not json",
        json.dumps(["a", "b"]),
        json.dumps({"chunk_ids": ["a", "a"]}),
        json.dumps({"chunk_ids": ["a", "new"]}),
        json.dumps({"chunk_ids": ["a"]}),
        json.dumps({"chunk_ids": ["a", "b"], "explanation": "extra"}),
    ],
)
def test_parse_rejects_invalid_or_changed_candidate_ids(response: str) -> None:
    with pytest.raises(ValueError):
        parse_ranked_ids(response, ["a", "b"])


def test_rerank_records_call_and_reorders_existing_hits() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, backend = _client([json.dumps({"chunk_ids": [second.chunk_id, first.chunk_id]})])

    hits, calls = _reranker().rerank(
        "DCP-T830DW paper jam", [first_hit, second_hit], [first, second], Deadline(10), llm
    )

    assert [hit.chunk_id for hit in hits] == [second.chunk_id, first.chunk_id]
    assert [hit.rank for hit in hits] == [1, 2]
    assert len(calls) == len(backend.calls) == 1
    assert calls[0].purpose == "rerank"
    assert calls[0].input_tokens > 0
    prompt = backend.calls[0]
    assert first.chunk_id in prompt and second.chunk_id in prompt


def test_invalid_response_preserves_completed_llm_call() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, _ = _client([json.dumps({"chunk_ids": [first.chunk_id, "unknown"]})])

    with pytest.raises(RerankError) as exc_info:
        _reranker().rerank("question", [first_hit, second_hit], [first, second], Deadline(10), llm)

    assert len(exc_info.value.calls) == 1
    assert exc_info.value.calls[0].purpose == "rerank"


def test_failed_retries_preserve_all_attempts() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, backend = _client([ConnectionError("offline"), ConnectionError("offline")])

    with pytest.raises(RerankError) as exc_info:
        _reranker().rerank("question", [first_hit, second_hit], [first, second], Deadline(10), llm)

    assert len(backend.calls) == 2
    assert [call.attempt for call in exc_info.value.calls] == [0, 1]
    assert all(call.purpose == "rerank" and call.error for call in exc_info.value.calls)


def test_insufficient_time_skips_llm_call() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, backend = _client([])
    reranker = LLMReranker(candidate_k=2, top_n=2, snippet_chars=100, min_remaining_s=20)

    with pytest.raises(RerankError) as exc_info:
        reranker.rerank("question", [first_hit, second_hit], [first, second], Deadline(10), llm)

    assert exc_info.value.calls == []
    assert backend.calls == []
