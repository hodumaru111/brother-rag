"""근거 발췌·재정렬 후보 축소 시 문서와 인용 번호를 보존한다."""

from datetime import UTC, datetime

from brag.config import load_config
from brag.generate.generator import verification_context
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.prompt import evidence_excerpt, format_context
from brag.generate.store import ChunkStore
from brag.pipeline import RagPipeline
from brag.retrieve.shortlist import shortlist_chunks
from brag.runtime import Deadline
from brag.schemas import Chunk, DocumentType, RetrievalHit, Stage, Status


def _chunk(doc: str, page: int, seq: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"{doc}:p{page:04d}:{seq:04d}",
        document_id=doc,
        document_type=DocumentType.LASER_MANUAL,
        applicable_models=["HL-L2464DW"],
        model_tag_source="table_row",
        title="사양표",
        page_start=page,
        page_end=page,
        source_url="https://example.invalid/manual",
        version="test",
        collected_at=datetime(2026, 11, 25, tzinfo=UTC),
        text=text,
    )


def test_shortlist_keeps_high_rank_and_first_hit_per_document() -> None:
    chunks = [
        _chunk("laser_ko", 1, 1, "첫째"),
        _chunk("laser_ko", 1, 2, "다른 표 행"),
        _chunk("laser_ko", 2, 1, "셋째"),
        _chunk("qsg_laser_ko", 1, 1, "빠른 설정 가이드"),
        _chunk("laser_ko", 3, 1, "다섯째"),
    ]
    selected = shortlist_chunks(chunks, 3)
    assert selected == [chunks[0], chunks[1], chunks[3]]
    assert len(chunks) == 5  # 원래 검색 후보는 그대로 남는다.


def test_excerpt_keeps_matching_table_row_and_footnote() -> None:
    body = "\n".join(
        [
            "표준 메모리 | 모델 | 용량",
            *[f"기타 사양 {i}: " + "무관한 내용 " * 6 for i in range(12)],
            "HL-L2464DW | 표준 메모리 | 128 MB",
            "※ 단위는 MB이며 옵션에 따라 달라집니다.",
        ]
    )
    excerpt = evidence_excerpt("HL-L2464DW 표준 메모리", body, 180)
    assert "HL-L2464DW | 표준 메모리 | 128 MB" in excerpt
    assert "※ 단위는 MB" in excerpt
    assert len(excerpt) <= 180


def test_indexed_context_and_verification_keep_original_citation_numbers() -> None:
    chunks = [
        _chunk("laser_ko", 1, 1, "첫 근거"),
        _chunk("laser_ko", 2, 1, "둘째 근거"),
        _chunk("qsg_laser_ko", 1, 1, "셋째 근거"),
        _chunk("laser_ko", 3, 1, "넷째 근거"),
    ]
    context = verification_context(
        "HL-L2464DW 설정",
        chunks,
        "설정 방법 [3]",
        mode="cited_plus_top",
        extra_chunks=1,
        max_chars_per_chunk=100,
    )
    assert "[1]" in context and "[3]" in context
    assert "[2]" not in context and "[4]" not in context
    assert format_context(chunks, indexes=[2]).startswith("[3]")


def test_uncited_draft_uses_full_context_for_recovery() -> None:
    chunks = [_chunk("laser_ko", i, 1, f"근거 {i}") for i in range(1, 4)]
    context = verification_context(
        "질문",
        chunks,
        "근거 없는 초안",
        mode="cited_plus_top",
        extra_chunks=0,
        max_chars_per_chunk=None,
    )
    assert all(f"[{i}]" in context for i in range(1, 4))


def test_pipeline_shortlist_preserves_full_retrieval_and_llm_usage() -> None:
    chunks = [_chunk("laser_ko", i, 1, f"후보 {i} 본문") for i in range(1, 5)]
    hits = [
        RetrievalHit(
            chunk_id=chunk.chunk_id,
            rank=i,
            score=1 / i,
            document_id=chunk.document_id,
            page_start=chunk.page_start,
            page_end=chunk.page_end,
            applicable_models=chunk.applicable_models,
        )
        for i, chunk in enumerate(chunks, 1)
    ]

    class Retriever:
        def search(self, query, models, top_k):
            return hits

    cfg = load_config("configs/experiments/A_vector.yaml")
    cfg["generation"]["model"] = "fake-model"
    cfg["top_k_final"] = 2
    cfg["optimization"]["llm_rerank"] = {
        "enabled": True,
        "candidates": 4,
        "shortlist_k": 3,
        "max_chars": 100,
        "min_remaining_s": 0,
    }
    backend = FakeBackend(['{"ids": [2, 1]}', "답변 [1]"])
    pipe = RagPipeline(
        cfg,
        retriever=Retriever(),
        store=ChunkStore(chunks),
        llm=LLMClient(cfg, backend=backend),
    )
    trace = {}
    result = pipe.answer("HL-L2464DW 설정", Deadline(10), trace)

    assert result.status == Status.ANSWERED
    assert len(result.retrieval[Stage.VECTOR]) == 4
    assert trace["candidates"] == [chunk.chunk_id for chunk in chunks]
    assert trace["rerank_shortlist"] == [chunk.chunk_id for chunk in chunks[:3]]
    assert chunks[3].text not in backend.calls[0]
    assert [call.purpose for call in result.llm_calls] == ["rerank", "generate"]
