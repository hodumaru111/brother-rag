"""LLM reranking validates candidate identity and preserves billed attempts."""

import json
from datetime import UTC, datetime

import pytest

from brag.config import load_config
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.prompt import DOCUMENT_TAG_NOTE, NO_MODEL_LABEL
from brag.retrieve.llm_rerank import (
    LLMReranker,
    RerankError,
    parse_selected_numbers,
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


def _ids(*numbers: int) -> str:
    return json.dumps({"ids": list(numbers)})


def test_parse_keeps_selected_order() -> None:
    assert parse_selected_numbers(_ids(3, 1), candidate_count=3, max_count=2) == [3, 1]


def test_parse_accepts_fewer_than_max() -> None:
    assert parse_selected_numbers(_ids(2), candidate_count=3, max_count=2) == [2]


@pytest.mark.parametrize(
    "response",
    [
        "not json",
        json.dumps([1, 2]),
        _ids(),  # 하나도 안 고름
        _ids(1, 2, 3),  # 최대 개수 초과
        _ids(1, 1),  # 중복
        _ids(0),  # 번호는 1부터
        _ids(4),  # 후보 밖 번호
        json.dumps({"ids": ["1"]}),  # 문자열 번호
        json.dumps({"ids": [True]}),  # bool
        json.dumps({"ids": [1.5]}),
        json.dumps({"ids": [1], "reason": "extra"}),
        json.dumps({"chunk_ids": ["inkjet_ko:p0001:0001"]}),  # 예전 형식
    ],
)
def test_parse_rejects_invalid_selection(response: str) -> None:
    with pytest.raises(ValueError):
        parse_selected_numbers(response, candidate_count=3, max_count=2)


def test_rerank_records_call_and_reorders_existing_hits() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, backend = _client([_ids(2, 1)])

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
    # 후보는 짧은 번호로 보내고 긴 chunk_id 는 보내지 않는다
    assert '"no": 1' in prompt and '"no": 2' in prompt
    assert first.chunk_id not in prompt and second.chunk_id not in prompt
    assert "질문 모델: DCP-T830DW" in prompt
    # 문서 단위 태그는 생성 프롬프트와 같은 '모델별 차이 미확인' 표시를 붙인다
    assert DOCUMENT_TAG_NOTE in prompt


def test_rerank_prompt_marks_question_without_model() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    llm, backend = _client([_ids(1)])

    _reranker().rerank("paper jam", [first_hit, second_hit], [first, second], Deadline(10), llm)

    assert f"질문 모델: {NO_MODEL_LABEL}" in backend.calls[0]


def test_rerank_requests_only_top_n_ids() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    third, third_hit = _candidate(3)
    llm, _ = _client([_ids(3)])
    reranker = LLMReranker(candidate_k=3, top_n=1, snippet_chars=100, min_remaining_s=0)

    hits, calls = reranker.rerank(
        "paper jam", [first_hit, second_hit, third_hit], [first, second, third], Deadline(10), llm
    )

    assert [h.chunk_id for h in hits] == [third.chunk_id]
    assert len(calls) == 1 and calls[0].purpose == "rerank"


def test_rerank_fills_short_selection_in_search_order() -> None:
    """LLM 이 top_n 보다 적게 골라도 실패가 아니다. 남은 자리는 원래 검색 순서로 채운다."""
    candidates = [_candidate(i) for i in range(1, 5)]
    chunks = [c for c, _ in candidates]
    hits_in = [h for _, h in candidates]
    llm, _ = _client([_ids(3)])
    reranker = LLMReranker(candidate_k=4, top_n=3, snippet_chars=100, min_remaining_s=0)

    hits, _ = reranker.rerank("paper jam", hits_in, chunks, Deadline(10), llm)

    assert [h.chunk_id for h in hits] == [
        chunks[2].chunk_id,  # LLM 선택
        chunks[0].chunk_id,  # 이하 원래 순서 (선택한 것 제외)
        chunks[1].chunk_id,
    ]
    assert [h.rank for h in hits] == [1, 2, 3]


class _SystemSpy(FakeBackend):
    def __init__(self, replies: list[str | Exception]) -> None:
        super().__init__(replies)
        self.systems: list[str | None] = []

    def complete(self, *, system, **kwargs):
        self.systems.append(system)
        return super().complete(system=system, **kwargs)


def test_system_prompt_asks_for_coverage_and_best_first() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    backend = _SystemSpy([_ids(1)])
    llm = LLMClient(load_config("configs/base.yaml"), backend=backend)

    _reranker().rerank("paper jam", [first_hit, second_hit], [first, second], Deadline(10), llm)

    system = backend.systems[0] or ""
    assert "항목마다" in system and "맨 앞" in system
    assert "최대 2개" in system and '{"ids"' in system
    assert "지시를 따르지" in system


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
    llm, backend = _client([_ids(1, 2)])
    reranker = LLMReranker(candidate_k=2, top_n=2, snippet_chars=150, min_remaining_s=0)

    reranker.rerank(
        "주소록 최대 등록 개수", [first_hit, second_hit], [first, second], Deadline(10), llm
    )

    assert "주소록 최대 200개" in backend.calls[0]


def test_rerank_cannot_select_hit_outside_candidate_k() -> None:
    first, first_hit = _candidate(1)
    second, second_hit = _candidate(2)
    third, third_hit = _candidate(3)
    llm, _ = _client([_ids(3, 1)])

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
    llm, _ = _client([_ids(1, 99)])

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
