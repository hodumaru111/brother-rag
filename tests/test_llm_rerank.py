"""LLM reranking validates candidate identity and preserves billed attempts."""

import json
from datetime import UTC, datetime

import pytest

from brag.config import load_config
from brag.generate.llm import FakeBackend, LLMClient
from brag.retrieve.llm_rerank import (
    LLMReranker,
    RerankError,
    parse_ranked_ids,
    select_snippet,
)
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


def test_parse_accepts_exact_shortlist_from_existing_candidates() -> None:
    response = json.dumps({"chunk_ids": ["c", "a"]})
    assert parse_ranked_ids(response, ["a", "b", "c"], expected_count=2) == ["c", "a"]


@pytest.mark.parametrize(
    "ids",
    [["a"], ["a", "b", "c"], ["a", "a"], ["a", "new"]],
)
def test_parse_rejects_wrong_shortlist_count_or_identity(ids: list[str]) -> None:
    with pytest.raises(ValueError):
        parse_ranked_ids(json.dumps({"chunk_ids": ids}), ["a", "b", "c"], expected_count=2)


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
    assert hits[0].page_start == second_hit.page_start
    assert hits[0].document_id == second_hit.document_id
    assert hits[0].applicable_models == second_hit.applicable_models
    assert len(calls) == len(backend.calls) == 1
    assert calls[0].purpose == "rerank"
    assert calls[0].input_tokens > 0
    prompt = backend.calls[0]
    assert first.chunk_id in prompt and second.chunk_id in prompt


def test_rerank_requests_only_top_n_ids() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    third, third_hit = _candidate(3)
    llm, _ = _client([json.dumps({"chunk_ids": [third.chunk_id]})])
    reranker = LLMReranker(candidate_k=3, top_n=1, snippet_chars=100, min_remaining_s=0)

    hits, calls = reranker.rerank(
        "paper jam", [first_hit, second_hit, third_hit], [first, second, third], Deadline(10), llm
    )

    assert [h.chunk_id for h in hits] == [third.chunk_id]
    assert len(calls) == 1 and calls[0].purpose == "rerank"


def test_snippet_keeps_late_relevant_value_and_page_header() -> None:
    body = "사양표 제목과 열 머리글 " + "다른 기능 설명 " * 90 + "주소록 등록 최대 200개"
    snippet = select_snippet("주소록에 등록 가능한 최대 개수", body, 160)
    assert len(snippet) <= 160
    assert snippet.startswith("사양표 제목과 열 머리글")
    assert "주소록 등록 최대 200개" in snippet


def test_snippet_without_matching_terms_keeps_tail() -> None:
    body = "표 제목 " + "다른 내용 " * 50 + "마지막 각주"
    snippet = select_snippet("무관한 질문", body, 100)
    assert len(snippet) <= 100
    assert "표 제목" in snippet and "마지막 각주" in snippet


def test_rerank_prompt_includes_late_relevant_value() -> None:
    first, first_hit = _candidate(1)
    first = first.model_copy(
        update={"text": "표 머리글 " + "다른 항목 " * 90 + "주소록 최대 200개"}
    )
    second, second_hit = _candidate(2)
    llm, backend = _client([json.dumps({"chunk_ids": [first.chunk_id, second.chunk_id]})])
    reranker = LLMReranker(candidate_k=2, top_n=2, snippet_chars=150, min_remaining_s=0)

    reranker.rerank(
        "주소록 최대 등록 개수", [first_hit, second_hit], [first, second], Deadline(10), llm
    )

    assert "주소록 최대 200개" in backend.calls[0]


def test_rerank_cannot_select_hit_outside_candidate_k() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    third, third_hit = _candidate(3)
    llm, _ = _client([json.dumps({"chunk_ids": [third.chunk_id, first.chunk_id]})])

    with pytest.raises(RerankError):
        _reranker().rerank(
            "question",
            [first_hit, second_hit, third_hit],
            [first, second, third],
            Deadline(10),
            llm,
        )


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
